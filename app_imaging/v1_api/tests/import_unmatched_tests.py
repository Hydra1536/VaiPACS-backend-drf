"""Import, the Mismatch list, attach and discard: the gaps beyond import_views_tests.py
(phase 7, BT7.x). Synthetic data only."""

import uuid
from datetime import UTC, datetime

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from pydicom.uid import generate_uid

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNoSecretInAudit
from app_imaging.models import Instance, UnmatchedInstance, UnmatchedStudy
from app_imaging.test_utils import (
    NAME_MARKER,
    makeDicomBytes,
    makeFakeDicomBytes,
    makeStudy,
)
from app_ris.enums import OrderStatusEnum
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

IMPORT_URL = reverse("app_imaging:v1:admin-import")
LIST_URL = reverse("app_imaging:v1:admin-unmatched-list")


def importFile(client, content, name="scan.dcm"):
    return client.post(
        IMPORT_URL, {"file": SimpleUploadedFile(name, content)}, format="multipart"
    )


def attachUrl(pk):
    return reverse("app_imaging:v1:admin-unmatched-attach", kwargs={"pk": pk})


def detailUrl(pk):
    return reverse("app_imaging:v1:admin-unmatched-detail", kwargs={"pk": pk})


def makeUnmatched(user, **fields):
    """A row plus one stored file (as the import would leave it)."""
    fields.setdefault("patient_name", "Doe^Jane")
    fields.setdefault("patient_id", "MRN-X1")
    fields.setdefault("accession_number", f"EXT-{uuid.uuid4().hex[:8]}")
    fields.setdefault("study_instance_uid", generate_uid())
    fields.setdefault("reason", "no_order")
    row = UnmatchedStudy.objects.create(**fields)
    content = makeDicomBytes(
        patient_id=row.patient_id, study_uid=row.study_instance_uid
    )
    key = default_storage.save(
        f"unmatched/{row.pk}/{uuid.uuid4()}.dcm", SimpleUploadedFile("a", content)
    )
    UnmatchedInstance.objects.create(
        unmatched_study=row,
        file_key=key,
        sha256="0" * 64,
        size_bytes=len(content),
        uploaded_by=user,
    )
    return row


@pytest.fixture
def open_study(tech, patient):
    return makeStudy(patient, tech[0], tagged=False)


@pytest.mark.django_db
class TestImportReasons:
    # BT7.1
    @pytest.mark.parametrize("closed", ["cancelled", "locked", "completed"])
    def test_closed_order_goes_to_mismatch_as_order_closed(self, tech, patient, closed):
        study = makeStudy(patient, tech[0], tagged=False)
        if closed == "cancelled":
            study.order.status = OrderStatusEnum.CANCELLED.value
            study.order.save(update_fields=["status"])
        elif closed == "completed":
            study.completed_at = timezone.now()
            study.save(update_fields=["completed_at"])
        else:
            study.locked_at = timezone.now()
            study.save(update_fields=["locked_at"])
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(tech[1], content), 202)

        assert (data["result"], data["reason"]) == ("unmatched", "order_closed")
        assert not Instance.objects.exists()

    # BT7.2
    def test_no_accession_at_all_is_no_order(self, tech, patient):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber=None)

        data = assertSuccess(importFile(tech[1], content), 202)

        assert data["reason"] == "no_order"

    # BT7.3
    def test_oversized_is_413_and_nothing_stored(self, tech, settings):
        settings.DICOM_MAX_FILE_MB = 1

        resp = importFile(tech[1], b"x" * (1024 * 1024 + 1))

        assertError(resp, 413, "file_too_large")
        assert not UnmatchedStudy.objects.exists()

    # BT7.4
    @pytest.mark.parametrize(
        "content",
        [b"", b"\0" * 128 + b"DICM", makeFakeDicomBytes(), b"<html>x</html>" * 20],
        ids=["empty", "magic-only", "unparseable", "html"],
    )
    def test_not_dicom_variants_are_422(self, tech, content):
        resp = importFile(tech[1], content)

        assert resp.status_code in (422,)
        assert not UnmatchedStudy.objects.exists()

    # BT7.5
    def test_missing_file_field_is_422(self, tech):
        resp = tech[1].post(IMPORT_URL, {}, format="multipart")

        assertValidationError(resp, "file")

    # BT7.6
    @pytest.mark.parametrize(
        "name", ["../../etc/passwd", "..\\..\\x.dcm", "a\x00b.dcm", "x.png.exe"]
    )
    def test_hostile_file_names_are_never_stored(self, tech, patient, name):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="EXT-NAME")

        data = assertSuccess(importFile(tech[1], content, name=name), 202)

        stored = UnmatchedStudy.objects.get(pk=data["unmatched_id"]).instances.get()
        assert stored.file_key.startswith("unmatched/")
        assert ".." not in stored.file_key and "passwd" not in stored.file_key

    # BT7.7
    def test_parallel_files_of_one_study_make_one_row(self, tech, patient):
        study_uid = generate_uid()
        for number in range(1, 4):
            content = makeDicomBytes(
                patient_id=patient.mrn,
                AccessionNumber="EXT-GRP",
                study_uid=study_uid,
                instance_number=number,
            )
            assertSuccess(importFile(tech[1], content), 202)

        assert UnmatchedStudy.objects.count() == 1
        assert UnmatchedInstance.objects.count() == 3

    # BT7.8
    def test_same_study_other_accession_is_another_row(self, tech, patient):
        study_uid = generate_uid()
        for accession in ("EXT-A", "EXT-B"):
            content = makeDicomBytes(
                patient_id=patient.mrn, AccessionNumber=accession, study_uid=study_uid
            )
            assertSuccess(importFile(tech[1], content), 202)

        assert UnmatchedStudy.objects.count() == 2

    # BT7.9
    @pytest.mark.parametrize(
        "role,allowed",
        # 2026-12-04: Front desk and Technologist import; the radiologist never does
        [("Technologist", True), ("Front desk", True), ("Admin", True),
         ("Radiologist", False)],
    )  # fmt: skip
    def test_import_role_matrix(self, role, allowed):
        from app_ris.test_utils import makeStaff

        _, client = makeStaff(role)
        content = makeDicomBytes(AccessionNumber="EXT-ROLE")

        resp = importFile(client, content)

        if allowed:
            assertSuccess(resp, 202)
        else:
            assertError(resp, 403, "permission_denied")
            assert not UnmatchedStudy.objects.exists()

    # BT7.10
    def test_import_anonymous_and_norm_user(
        self, api_client, create_user_and_client_for_test_case
    ):
        content = makeDicomBytes()
        assert importFile(api_client, content).status_code == 401

        _, client, _ = create_user_and_client_for_test_case()
        assert importFile(client, content).status_code == 403
        assert not UnmatchedStudy.objects.exists()

    # BT7.11
    def test_get_on_import_is_405_and_json_body_is_rejected(self, tech):
        assert tech[1].get(IMPORT_URL).status_code == 405
        resp = tech[1].post(IMPORT_URL, {"file": "x"}, format="json")
        assert resp.status_code in (415, 422)

    # BT7.12
    def test_dob_never_in_import_response_or_audit(self, tech, patient):
        content = makeDicomBytes(
            patient_id=patient.mrn,
            AccessionNumber="EXT-DOB",
            PatientBirthDate="19620304",
        )

        resp = importFile(tech[1], content)

        assertSuccess(resp, 202)
        assert "19620304" not in resp.content.decode()
        assertNoSecretInAudit("19620304", "1962", NAME_MARKER, patient.mrn)

    # BT7.13
    def test_import_audit_holds_no_phi(self, tech, patient):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="EXT-AUD")

        importFile(tech[1], content)

        row = assertAudited(audit_actions.UNMATCHED_RECEIVE, actor=tech[0])
        assert row.changes == {"reason": "no_order"}
        assertNoSecretInAudit("EXT-AUD", NAME_MARKER, patient.mrn)


@pytest.mark.django_db
class TestUnmatchedList:
    # BT7.14
    def test_list_shape_and_no_store(self, tech):
        makeUnmatched(tech[0])

        resp = tech[1].get(LIST_URL)

        rows = assertPaginated(resp)
        assert set(rows[0]) == {
            "id", "patient_name", "patient_id", "accession_number",
            "study_instance_uid", "reason", "reason_label", "received_at",
            "instance_count",
        }  # fmt: skip
        assert rows[0]["instance_count"] == 1 and rows[0]["reason_label"] == "No order"
        assert "no-store" in resp["Cache-Control"]

    # BT7.15
    @pytest.mark.parametrize(
        "field,value,q",
        [
            ("patient_name", "Zorro^Mina", "zorro"),
            ("patient_id", "MRN-ZZ77", "zz77"),
            ("accession_number", "EXT-QQ99", "qq99"),
            ("study_instance_uid", "1.2.3.4.5.6.7", "4.5.6"),
            ("reason", "patient_mismatch", "patient mismatch"),
        ],
    )
    def test_search_covers_every_column(self, tech, field, value, q):
        makeUnmatched(tech[0], **{field: value})
        makeUnmatched(tech[0], patient_name="Other^One")

        rows = assertPaginated(tech[1].get(LIST_URL, {"q": q}))

        assert len(rows) == 1 and rows[0][field] == value

    # BT7.16
    def test_search_by_received_date_day_first(self, tech):
        row = makeUnmatched(tech[0])
        stamp = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
        UnmatchedStudy.objects.filter(pk=row.pk).update(received_at=stamp)
        makeUnmatched(tech[0])

        rows = assertPaginated(tech[1].get(LIST_URL, {"q": "04/03/2026"}))

        assert [r["id"] for r in rows] == [str(row.pk)]

    # BT7.17
    @pytest.mark.parametrize(
        "q,ok", [("a", False), ("ab", True), ("x" * 80, True), ("x" * 81, False)]
    )
    def test_q_length_rules(self, tech, q, ok):
        resp = tech[1].get(LIST_URL, {"q": q})

        if ok:
            assertPaginated(resp)
        else:
            assertValidationError(resp, "q")

    # BT7.18
    @pytest.mark.parametrize(
        "q", ["' OR '1'='1", "1; DROP TABLE x--", "{{7*7}}", "%%", "a" * 50 + "!"]
    )
    def test_hostile_q_is_inert(self, tech, q):
        makeUnmatched(tech[0])

        resp = tech[1].get(LIST_URL, {"q": q})

        assert resp.status_code == 200 and resp.json()["count"] == 0
        assert UnmatchedStudy.objects.count() == 1

    # BT7.19
    def test_paging_and_order_newest_first(self, tech):
        for _ in range(3):
            makeUnmatched(tech[0])

        body = tech[1].get(LIST_URL, {"page_size": 2}).json()
        page2 = tech[1].get(LIST_URL, {"page_size": 2, "page": 2}).json()

        assert body["count"] == 3 and len(body["results"]) == 2
        assert body["next"] and len(page2["results"]) == 1
        stamps = [r["received_at"] for r in body["results"]]
        assert stamps == sorted(stamps, reverse=True)
        assert tech[1].get(LIST_URL, {"page_size": 101}).status_code in (200, 422)

    # BT7.20
    def test_audit_has_query_flag_never_the_text(self, tech):
        makeUnmatched(tech[0], patient_name=f"{NAME_MARKER}^X")

        tech[1].get(LIST_URL, {"q": NAME_MARKER.lower()})

        row = assertAudited(audit_actions.UNMATCHED_VIEW, actor=tech[0])
        assert row.changes == {"has_query": True, "results": 1}
        assertNoSecretInAudit(NAME_MARKER, NAME_MARKER.lower())

    # BT7.21
    def test_search_text_is_not_logged(self, tech, caplog):
        caplog.set_level("DEBUG")

        tech[1].get(LIST_URL, {"q": "zzsearchmarker"})

        assert "zzsearchmarker" not in caplog.text

    # BT7.22
    @pytest.mark.parametrize(
        "role,code",
        [
            ("Technologist", 200),
            ("Front desk", 200),
            ("Admin", 200),
            ("Radiologist", 403),
        ],
    )
    def test_list_role_matrix(self, role, code):
        from app_ris.test_utils import makeStaff

        assert makeStaff(role)[1].get(LIST_URL).status_code == code

    # BT7.23
    def test_list_anonymous_401(self, api_client):
        assert api_client.get(LIST_URL).status_code == 401
        assert not AuditLog.objects.filter(action=audit_actions.UNMATCHED_VIEW).exists()


@pytest.mark.django_db
class TestAttachMore:
    @pytest.fixture
    def row(self, tech, patient):
        return makeUnmatched(tech[0], patient_id=patient.mrn)

    # BT7.24
    def test_attach_cancelled_order_is_409_and_row_kept(self, tech, row, open_study):
        order = open_study.order
        order.status = OrderStatusEnum.CANCELLED.value
        order.save(update_fields=["status"])

        resp = tech[1].post(
            attachUrl(row.pk), {"order_id": str(order.pk)}, format="json"
        )

        assertError(resp, 409, "order_cancelled")
        assert UnmatchedStudy.objects.filter(pk=row.pk).exists()
        assert not Instance.objects.exists()

    # BT7.25
    def test_attach_to_locked_study_is_409(self, tech, row, open_study):
        open_study.locked_at = timezone.now()
        open_study.save(update_fields=["locked_at"])

        resp = tech[1].post(
            attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
        )

        assertError(resp, 409, "series_locked")
        assert UnmatchedStudy.objects.filter(pk=row.pk).exists()

    # BT7.26
    def test_attach_unknown_order_is_422(self, tech, row):
        resp = tech[1].post(
            attachUrl(row.pk), {"order_id": str(uuid.uuid4())}, format="json"
        )

        assertValidationError(resp, "order_id")
        assert UnmatchedStudy.objects.filter(pk=row.pk).exists()

    # BT7.27
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"order_id": None},
            {"order_id": "abc"},
            {"order_id": 5},
            {"order_id": ["x"]},
        ],
    )
    def test_attach_bad_order_id_is_422(self, tech, row, body):
        assertValidationError(
            tech[1].post(attachUrl(row.pk), body, format="json"), "order_id"
        )

    # BT7.28
    def test_attach_order_of_soft_deleted_patient_is_422(
        self, tech, patient, row, open_study
    ):
        patient.deleted_at = timezone.now()
        patient.save(update_fields=["deleted_at"])

        resp = tech[1].post(
            attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
        )

        assertValidationError(resp, "order_id")

    # BT7.29
    def test_second_attach_is_404(self, tech, row, open_study):
        body = {"order_id": str(open_study.order_id)}
        assertSuccess(tech[1].post(attachUrl(row.pk), body, format="json"))

        resp = tech[1].post(attachUrl(row.pk), body, format="json")

        assertError(resp, 404, "not_found")
        assert Instance.objects.count() == 1

    # BT7.30
    def test_attach_unknown_id_is_404(self, tech):
        resp = tech[1].post(
            attachUrl(uuid.uuid4()), {"order_id": str(uuid.uuid4())}, format="json"
        )

        assertError(resp, 404, "not_found")

    # BT7.31
    def test_attach_audit_has_ids_only(self, tech, row, open_study):
        tech[1].post(
            attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
        )

        audit = assertAudited(audit_actions.UNMATCHED_ATTACH, actor=tech[0])
        assert audit.changes["instance_count"] == 1
        assertNoSecretInAudit(row.patient_name, row.patient_id)

    # BT7.32
    def test_attach_role_matrix(self, row, open_study):
        from app_ris.test_utils import makeStaff

        resp = makeStaff("Radiologist")[1].post(
            attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
        )
        assert resp.status_code == 403
        assert (
            makeStaff("Front desk")[1]
            .post(
                attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
            )
            .status_code
            == 200
        )

    # BT7.33
    def test_attach_anonymous_401(self, api_client, row, open_study):
        resp = api_client.post(
            attachUrl(row.pk), {"order_id": str(open_study.order_id)}, format="json"
        )

        assert resp.status_code == 401
        assert UnmatchedStudy.objects.filter(pk=row.pk).exists()

    # BT7.34
    def test_attach_path_id_must_be_a_uuid(self, tech):
        from django.urls import NoReverseMatch

        with pytest.raises(NoReverseMatch):
            attachUrl("../etc")
        resp = tech[1].post(
            "/imaging/v1/admin/unmatched/..%2f..%2fx/attach", {}, format="json"
        )
        assert resp.status_code == 404


@pytest.mark.django_db
class TestDiscard:
    # BT7.35
    def test_admin_discards_row_and_files(
        self, admin_staff, tech, django_capture_on_commit_callbacks
    ):
        row = makeUnmatched(tech[0])
        key = row.instances.get().file_key

        # files are deleted in transaction.on_commit, after the rows
        with django_capture_on_commit_callbacks(execute=True):
            resp = admin_staff[1].delete(detailUrl(row.pk))

        assert resp.status_code == 204
        assert not UnmatchedStudy.objects.filter(pk=row.pk).exists()
        assert not UnmatchedInstance.objects.exists()
        assert not default_storage.exists(key)
        audit = assertAudited(audit_actions.UNMATCHED_DISCARD, actor=admin_staff[0])
        assert audit.changes == {"reason": "no_order", "instance_count": 1}

    # BT7.36
    @pytest.mark.parametrize("role", ["Technologist", "Radiologist", "Front desk"])
    def test_only_admin_may_discard(self, tech, role):
        from app_ris.test_utils import makeStaff

        row = makeUnmatched(tech[0])

        resp = makeStaff(role)[1].delete(detailUrl(row.pk))

        assertError(resp, 403, "permission_denied")
        assert UnmatchedStudy.objects.filter(pk=row.pk).exists()
        assert default_storage.exists(row.instances.get().file_key)

    # BT7.37
    def test_discard_twice_and_anonymous(self, admin_staff, tech, api_client):
        row = makeUnmatched(tech[0])
        assert api_client.delete(detailUrl(row.pk)).status_code == 401

        assert admin_staff[1].delete(detailUrl(row.pk)).status_code == 204
        assertError(admin_staff[1].delete(detailUrl(row.pk)), 404, "not_found")

    # BT7.38
    def test_discard_unknown_id_404_and_get_405(self, admin_staff):
        assertError(admin_staff[1].delete(detailUrl(uuid.uuid4())), 404, "not_found")
        assert admin_staff[1].get(detailUrl(uuid.uuid4())).status_code == 405
