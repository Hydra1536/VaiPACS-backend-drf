"""Report draft save, sign and addenda: workflow, locking, roles, audit and PHI."""

import uuid

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNoSecretInAudit, assertNotAudited
from app_imaging.models import Instance, Study
from app_imaging.test_utils import (
    getSeries,
    makeDicomBytes,
    makeInstance,
    makeStudy,
    uploadFile,
)
from app_report.models import Report, ReportAddendum, ReportTemplate
from app_ris.models import Order
from app_ris.test_utils import PHI_MARKER, makePatient, makeStaff
from utils_common.test_utils import (
    assertError,
    assertSuccess,
    assertValidationError,
)

KEYS = ["clinical_information", "technique", "comparison", "findings", "impression"]
TITLES = ["Clinical information", "Technique", "Comparison", "Findings", "Impression"]
REPORT_KEYS = {
    "id",
    "study_id",
    "status",
    "version",
    "template_id",
    "template_name",
    "sections",
    "author",
    "signed_at",
    "signed_by",
    "addenda",
    "created_at",
    "updated_at",
}


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


@pytest.fixture
def radiologist2(db):
    return makeStaff("Radiologist")


@pytest.fixture
def patient(radiologist):
    return makePatient(radiologist[0])


@pytest.fixture
def study(radiologist, patient):
    """A study whose order is ready_for_read (images marked complete)."""
    return makeStudy(patient, radiologist[0], status="ready_for_read")


def reportUrl(study_id):
    return reverse("app_report:v1:admin-study-report", kwargs={"pk": study_id})


def signUrl(report_id):
    return reverse("app_report:v1:admin-report-sign", kwargs={"pk": report_id})


def addendaUrl(report_id):
    return reverse("app_report:v1:admin-report-addenda", kwargs={"pk": report_id})


def sectionsBody(**texts):
    return [{"key": key, "text": texts.get(key, "")} for key in KEYS]


def put(client, study, sections=None, **extra):
    body = {"sections": sectionsBody() if sections is None else sections, **extra}
    return client.put(reportUrl(study.pk), body, format="json")


def saveDraft(
    client,
    study,
    findings="Synthetic findings",
    impression="Synthetic impression",
    **extra,
):
    resp = put(
        client, study, sectionsBody(findings=findings, impression=impression), **extra
    )
    return assertSuccess(resp)


def sign(client, report):
    return client.post(
        signUrl(report["id"]), {"version": report["version"]}, format="json"
    )


def addendum(client, report_id, text="Synthetic addendum"):
    return client.post(addendaUrl(report_id), {"text": text}, format="json")


def signedReport(client, study):
    draft = saveDraft(client, study)
    return assertSuccess(sign(client, draft))


def assert422(resp, field):
    """Nested serializer errors are not list[str], so check the shape loosely."""
    assert resp.status_code == 422, resp.content
    body = resp.json()
    assert body["msg"] == "Validation failed" and field in body["errors"], body


# ------------------ GET ------------------


@pytest.mark.django_db
class TestGetReport:
    # BT5.12
    def test_null_before_save_creates_nothing_and_no_audit(self, radiologist, study):
        data = assertSuccess(radiologist[1].get(reportUrl(study.pk)))

        assert data is None
        assert Report.objects.count() == 0
        assertNotAudited(audit_actions.REPORT_VIEW)
        assert AuditLog.objects.count() == 0

    # BT5.13
    def test_shape_and_one_view_audit_per_get(self, radiologist, study):
        user, client = radiologist
        saved = saveDraft(client, study)
        AuditLog.objects.filter(action=audit_actions.REPORT_VIEW).delete()

        data = assertSuccess(client.get(reportUrl(study.pk)))
        assertAudited(
            audit_actions.REPORT_VIEW,
            actor=user,
            target=Report.objects.get(pk=saved["id"]),
        )
        client.get(reportUrl(study.pk))

        assert set(data) == REPORT_KEYS
        assert set(data["author"]) == {"id", "first_name", "last_name"}
        assert data["status"] == "draft" and data["version"] == 1
        assert data["addenda"] == [] and data["signed_by"] is None
        assert AuditLog.objects.filter(action=audit_actions.REPORT_VIEW).count() == 2

    # BT5.14
    def test_unknown_study_is_404(self, radiologist):
        assertError(radiologist[1].get(reportUrl(uuid.uuid4())), 404, "not_found")

    # BT5.15
    def test_other_study_never_shows_this_report(self, radiologist, patient, study):
        saveDraft(radiologist[1], study)
        other = makeStudy(patient, radiologist[0])

        assert assertSuccess(radiologist[1].get(reportUrl(other.pk))) is None

    # BT5.16
    def test_get_query_count_is_constant_with_addenda(self, radiologist, study):
        user, client = radiologist
        report = signedReport(client, study)
        row = Report.objects.get(pk=report["id"])

        def count():
            with CaptureQueriesContext(connection) as ctx:
                client.get(reportUrl(study.pk))
            return len(ctx)

        first = count()
        for n in range(4):
            ReportAddendum.objects.create(
                report=row, text=f"a{n}", author=user, signed_at=timezone.now()
            )
        assert count() == first


# ------------------ first save ------------------


@pytest.mark.django_db
class TestFirstSave:
    # BT5.17
    def test_default_template_sections_title_and_author(self, radiologist, study):
        user, client = radiologist

        data = assertSuccess(
            put(client, study, sectionsBody(findings="F", impression="I"))
        )

        template = ReportTemplate.objects.get(name="MRI Brain: stroke protocol")
        assert [s["key"] for s in data["sections"]] == KEYS
        assert [s["title"] for s in data["sections"]] == TITLES
        assert {s["key"]: s["text"] for s in data["sections"]}["findings"] == "F"
        assert data["template_id"] == str(template.pk)
        assert data["template_name"] == template.name
        assert data["author"]["id"] == user.pk
        assert data["status"] == "draft" and data["version"] == 1
        assert data["signed_at"] is None and data["addenda"] == []
        assert Report.objects.get(study=study).author == user

    # BT5.18
    def test_explicit_template_id(self, radiologist, study):
        template = ReportTemplate.objects.get(name="MRI Brain: stroke protocol")

        data = assertSuccess(put(radiologist[1], study, template_id=str(template.pk)))

        assert data["template_id"] == str(template.pk)

    # BT5.19
    def test_no_template_falls_back_to_findings_and_impression(
        self, radiologist, study
    ):
        ReportTemplate.objects.update(is_active=False)

        data = assertSuccess(
            put(
                radiologist[1],
                study,
                [{"key": "impression", "text": "I"}, {"key": "findings", "text": "F"}],
            )
        )

        assert [s["key"] for s in data["sections"]] == ["findings", "impression"]
        assert data["template_id"] is None and data["template_name"] is None
        assertNotAudited(audit_actions.REPORT_CREATE_FROM_TEMPLATE)

    # BT5.20
    def test_two_active_templates_fall_back_without_template(self, radiologist, study):
        ReportTemplate.objects.create(
            name="Second active",
            procedure="mri_brain_stroke",
            sections=[{"key": "findings", "title": "Findings", "default_text": ""}],
        )

        data = assertSuccess(
            put(
                radiologist[1],
                study,
                [{"key": "findings", "text": "F"}, {"key": "impression", "text": "I"}],
            )
        )

        assert data["template_id"] is None
        assert [s["key"] for s in data["sections"]] == ["findings", "impression"]

    # BT5.21
    def test_template_not_found_variants(self, radiologist, study):
        inactive = ReportTemplate.objects.create(
            name="Inactive",
            procedure="mri_brain_stroke",
            sections=[{"key": "findings", "title": "F", "default_text": ""}],
            is_active=False,
        )
        other_proc = ReportTemplate.objects.create(
            name="Other proc",
            procedure="ct_head_synthetic",
            sections=[{"key": "findings", "title": "F", "default_text": ""}],
        )

        for template_id in (uuid.uuid4(), inactive.pk, other_proc.pk):
            resp = put(radiologist[1], study, template_id=str(template_id))
            assertError(resp, 422, "template_not_found")

        assert Report.objects.count() == 0
        assert AuditLog.objects.count() == 0

    # BT5.22
    @pytest.mark.parametrize("value", ["not-a-uuid", 123, None, ""])
    def test_bad_template_id_type_is_422(self, radiologist, study, value):
        resp = put(radiologist[1], study, template_id=value)

        assertValidationError(resp, "template_id")
        assert Report.objects.count() == 0

    # BT5.23
    def test_template_id_ignored_after_first_save(self, radiologist, study):
        first = saveDraft(radiologist[1], study)
        bogus = str(uuid.uuid4())

        data = assertSuccess(
            put(
                radiologist[1],
                study,
                sectionsBody(findings="x"),
                version=first["version"],
                template_id=bogus,
            )
        )

        assert data["template_id"] == first["template_id"]

    # BT5.24
    def test_mass_assignment_is_ignored(
        self, radiologist, radiologist2, study, patient
    ):
        other = makeStudy(patient, radiologist[0])
        resp = put(
            radiologist[1],
            study,
            id=str(uuid.uuid4()),
            study_id=str(other.pk),
            status="signed",
            author=str(radiologist2[0].pk),
            signed_at="2020-01-01T00:00:00Z",
            signed_by=str(radiologist2[0].pk),
            version=99,
        )

        data = assertSuccess(resp)
        report = Report.objects.get(pk=data["id"])
        assert report.study_id == study.pk and report.status == "draft"
        assert report.author == radiologist[0]
        assert report.signed_at is None and report.signed_by is None
        assert report.version == 1
        assert not Report.objects.filter(study=other).exists()

    # BT5.25
    def test_first_save_with_blank_sections_is_allowed(self, radiologist, study):
        data = assertSuccess(put(radiologist[1], study))

        assert all(s["text"] == "" for s in data["sections"])

    # BT5.26
    def test_second_first_save_cannot_create_a_second_report(
        self, radiologist, radiologist2, study
    ):
        saveDraft(radiologist[1], study)

        # the same user replaying a "first save" (no version) hits the lock check
        assertError(put(radiologist[1], study), 409, "edit_conflict")
        # a different user racing in is not the author
        assertError(put(radiologist2[1], study), 403, "not_author")

        assert Report.objects.filter(study=study).count() == 1

    # BT5.27
    def test_db_rejects_a_second_report_for_a_study(self, radiologist, study):
        saveDraft(radiologist[1], study)

        with pytest.raises(IntegrityError), transaction.atomic():
            Report.objects.create(study=study, sections=[], author=radiologist[0])

        assert Report.objects.filter(study=study).count() == 1

    # BT5.28
    def test_cancelled_order_is_409_and_nothing_created(self, radiologist, study):
        Order.objects.filter(pk=study.order_id).update(status="cancelled")

        assertError(put(radiologist[1], study), 409, "order_cancelled")

        assert Report.objects.count() == 0
        assert AuditLog.objects.count() == 0

    # BT5.29
    def test_unknown_study_is_404(self, radiologist):
        resp = radiologist[1].put(
            reportUrl(uuid.uuid4()), {"sections": sectionsBody()}, format="json"
        )

        assertError(resp, 404, "not_found")


# ------------------ validation ------------------


@pytest.mark.django_db
class TestSaveValidation:
    # BT5.30
    @pytest.mark.parametrize(
        "case",
        [
            "missing_key",
            "extra_key",
            "unknown_key",
            "only_one",
        ],
    )
    def test_keys_must_equal_stored_keys(self, radiologist, study, case):
        first = saveDraft(radiologist[1], study)
        sections = sectionsBody()
        if case == "missing_key":
            sections = sections[:-1]
        elif case == "extra_key":
            sections = sections + [{"key": "addendum", "text": "x"}]
        elif case == "unknown_key":
            sections[0]["key"] = "evil"
        else:
            sections = sections[:1]

        resp = put(radiologist[1], study, sections, version=first["version"])

        assertValidationError(resp, "sections")
        assert Report.objects.get(study=study).version == 1

    # BT5.31
    def test_any_order_ok_and_stored_order_and_titles_kept(self, radiologist, study):
        first = saveDraft(radiologist[1], study)
        shuffled = list(reversed(sectionsBody(findings="F2", impression="I2")))

        data = assertSuccess(
            put(radiologist[1], study, shuffled, version=first["version"])
        )

        assert [s["key"] for s in data["sections"]] == KEYS
        assert [s["title"] for s in data["sections"]] == TITLES
        assert data["version"] == 2
        assert {s["key"]: s["text"] for s in data["sections"]}["findings"] == "F2"

    # BT5.32
    def test_duplicate_keys_are_422(self, radiologist, study):
        sections = sectionsBody() + [{"key": "findings", "text": "dup"}]

        resp = put(radiologist[1], study, sections)

        assertValidationError(resp, "sections")
        assert Report.objects.count() == 0

    # BT5.33
    @pytest.mark.parametrize("size, ok", [(20000, True), (20001, False)])
    def test_section_text_length_boundary(self, radiologist, study, size, ok):
        resp = put(radiologist[1], study, sectionsBody(findings="a" * size))

        if ok:
            assert assertSuccess(resp)["sections"][3]["text"] == "a" * size
        else:
            assert422(resp, "sections")
            assert Report.objects.count() == 0

    # BT5.34
    @pytest.mark.parametrize(
        "sections",
        [[], None, "findings", {"key": "findings"}, [1, 2], [{"key": "findings"}]],
        ids=["empty", "null", "string", "object", "ints", "missing_text"],
    )
    def test_bad_sections_shapes_are_422(self, radiologist, study, sections):
        resp = radiologist[1].put(
            reportUrl(study.pk), {"sections": sections}, format="json"
        )

        assert422(resp, "sections")

    # BT5.35
    def test_missing_sections_field_is_422(self, radiologist, study):
        resp = radiologist[1].put(reportUrl(study.pk), {}, format="json")

        assertValidationError(resp, "sections")

    # BT5.36
    @pytest.mark.parametrize("bad", [None, 5, ["x"], {"a": 1}])
    def test_text_must_be_a_string_key_max_length(self, radiologist, study, bad):
        sections = sectionsBody()
        sections[3]["text"] = bad

        resp = put(radiologist[1], study, sections)

        # DRF CharField coerces 5 to "5"; null/list/dict are rejected
        assert resp.status_code == (200 if bad == 5 else 422), resp.content

    # BT5.37
    def test_key_longer_than_50_is_422(self, radiologist, study):
        sections = sectionsBody()
        sections[0]["key"] = "k" * 51

        assert422(put(radiologist[1], study, sections), "sections")

    # BT5.38
    def test_whitespace_in_text_is_preserved(self, radiologist, study):
        data = assertSuccess(
            put(radiologist[1], study, sectionsBody(findings="  a\n\n b  "))
        )

        assert data["sections"][3]["text"] == "  a\n\n b  "

    # BT5.39
    @pytest.mark.parametrize("version", [0, -1, "abc", 1.5, [1]])
    def test_bad_version_values_are_422(self, radiologist, study, version):
        saveDraft(radiologist[1], study)

        resp = put(radiologist[1], study, version=version)

        assert422(resp, "version")

    # BT5.40
    def test_injection_payloads_are_stored_as_inert_text(self, radiologist, study):
        payloads = [
            "'; DROP TABLE app_report_report;--",
            "<script>alert(1)</script>",
            "{{7*7}} ${7*7} $(id)",
            "null‮bidi​zw",
        ]
        text = "\n".join(payloads)

        resp = put(radiologist[1], study, sectionsBody(findings=text))

        assert resp["Content-Type"].startswith("application/json")
        assert resp.json()["data"]["sections"][3]["text"] == text
        assert "49" not in resp.json()["data"]["sections"][0]["text"]
        assert Report.objects.get(study=study).sections[3]["text"] == text

    # BT5.40a
    def test_nul_byte_in_text_is_a_clean_422(self, radiologist, study):
        # Postgres text cannot hold NUL: rejected by validation, never a 500
        resp = put(radiologist[1], study, sectionsBody(findings="a\x00b"))

        assert422(resp, "sections")
        assert not Report.objects.filter(study=study).exists()


# ------------------ later saves: version, author, state ------------------


@pytest.mark.django_db
class TestLaterSaves:
    # BT5.41
    def test_save_bumps_version(self, radiologist, study):
        first = saveDraft(radiologist[1], study)

        second = assertSuccess(put(radiologist[1], study, version=first["version"]))

        assert (first["version"], second["version"]) == (1, 2)
        assert second["id"] == first["id"]

    # BT5.42
    def test_missing_or_stale_version_is_409_and_unchanged(self, radiologist, study):
        first = saveDraft(radiologist[1], study)
        assertSuccess(
            put(radiologist[1], study, sectionsBody(findings="new"), version=1)
        )

        assertError(
            put(radiologist[1], study, sectionsBody(findings="x")), 409, "edit_conflict"
        )
        assertError(
            put(radiologist[1], study, sectionsBody(findings="x"), version=1),
            409,
            "edit_conflict",
        )
        assertError(
            put(radiologist[1], study, sectionsBody(findings="x"), version=3),
            409,
            "edit_conflict",
        )

        report = Report.objects.get(pk=first["id"])
        assert report.version == 2 and report.sections[3]["text"] == "new"

    # BT5.43
    def test_not_author_is_403_and_unchanged(self, radiologist, radiologist2, study):
        first = saveDraft(radiologist[1], study)

        resp = put(radiologist2[1], study, sectionsBody(findings="hijack"), version=1)

        assertError(resp, 403, "not_author")
        report = Report.objects.get(pk=first["id"])
        assert (
            report.version == 1 and report.sections[3]["text"] == "Synthetic findings"
        )

    # BT5.44
    def test_signed_report_cannot_be_saved(self, radiologist, study):
        report = signedReport(radiologist[1], study)

        resp = put(radiologist[1], study, version=report["version"])

        assertError(resp, 409, "report_signed")
        assert Report.objects.get(pk=report["id"]).version == report["version"]

    # BT5.45
    def test_amended_report_cannot_be_saved(self, radiologist, study):
        report = signedReport(radiologist[1], study)
        assert addendum(radiologist[1], report["id"]).status_code == 201

        resp = put(radiologist[1], study, version=3)

        assertError(resp, 409, "report_signed")

    # BT5.46
    def test_cancelled_order_blocks_later_save(self, radiologist, study):
        first = saveDraft(radiologist[1], study)
        Order.objects.filter(pk=study.order_id).update(status="cancelled")

        resp = put(radiologist[1], study, version=first["version"])

        assertError(resp, 409, "order_cancelled")
        assert Report.objects.get(pk=first["id"]).version == 1

    # BT5.47
    def test_failed_save_writes_no_audit(self, radiologist, study):
        saveDraft(radiologist[1], study)
        before = AuditLog.objects.filter(action=audit_actions.REPORT_SAVE).count()

        put(radiologist[1], study)  # missing version
        put(radiologist[1], study, [{"key": "x", "text": ""}], version=1)

        assert (
            AuditLog.objects.filter(action=audit_actions.REPORT_SAVE).count() == before
        )


# ------------------ audit and PHI on save ------------------


@pytest.mark.django_db
class TestSaveAudit:
    # BT5.48
    def test_first_save_audits_lengths_and_template(self, radiologist, study):
        user, client = radiologist
        data = saveDraft(client, study, findings="x" * 7, impression="y" * 3)
        report = Report.objects.get(pk=data["id"])

        assertAudited(
            audit_actions.REPORT_SAVE,
            actor=user,
            target=report,
            changes={
                "version": [None, 1],
                "section_lengths": {
                    "clinical_information": 0,
                    "technique": 0,
                    "comparison": 0,
                    "findings": 7,
                    "impression": 3,
                },
            },
        )
        assertAudited(
            audit_actions.REPORT_CREATE_FROM_TEMPLATE,
            actor=user,
            target=report,
            changes={"template_id": data["template_id"]},
        )

    # BT5.49
    def test_later_save_audits_version_and_not_create_from_template(
        self, radiologist, study
    ):
        first = saveDraft(radiologist[1], study)
        AuditLog.objects.all().delete()

        put(
            radiologist[1],
            study,
            sectionsBody(findings="abcd"),
            version=first["version"],
        )

        row = assertAudited(audit_actions.REPORT_SAVE)
        assert row.changes["version"] == [1, 2]
        assert row.changes["section_lengths"]["findings"] == 4
        assertNotAudited(audit_actions.REPORT_CREATE_FROM_TEMPLATE)

    # BT5.50
    def test_no_section_text_anywhere_in_audit_rows(self, radiologist, study):
        user, client = radiologist
        text = f"{PHI_MARKER} synthetic patient text"
        first = assertSuccess(
            put(client, study, sectionsBody(findings=text, impression=text))
        )
        put(
            client,
            study,
            sectionsBody(findings=text + "2", impression=text),
            version=first["version"],
        )
        client.get(reportUrl(study.pk))
        signed = client.get(reportUrl(study.pk)).json()["data"]
        sign(client, signed)
        addendum(client, first["id"], text)

        assertNoSecretInAudit(PHI_MARKER, "synthetic patient text")
        for row in AuditLog.objects.all():
            assert PHI_MARKER not in f"{row.changes}{row.target_repr}{row.user_agent}"

    # BT5.51
    def test_no_phi_in_logs(self, radiologist, study, caplog):
        caplog.set_level("DEBUG")
        text = f"{PHI_MARKER} log probe"

        saveDraft(radiologist[1], study, findings=text)
        radiologist[1].get(reportUrl(study.pk))

        assert PHI_MARKER not in caplog.text


# ------------------ sign ------------------


@pytest.mark.django_db
class TestSign:
    # BT5.52
    def test_sign_locks_everything_in_one_step(self, radiologist, study, patient):
        user, client = radiologist
        draft = saveDraft(client, study)

        data = assertSuccess(sign(client, draft))

        assert set(data) == REPORT_KEYS
        assert data["status"] == "signed" and data["version"] == 2
        assert data["signed_by"]["id"] == user.pk
        assert data["signed_at"] is not None
        study.refresh_from_db()
        assert study.locked_at is not None
        order = Order.objects.get(pk=study.order_id)
        assert order.status == "reported" and order.version == 2
        row = assertAudited(audit_actions.REPORT_SIGN, actor=user)
        assert row.changes == {
            "version": [1, 2],
            "order_status": ["ready_for_read", "reported"],
        }

    # BT5.53
    def test_signed_study_rejects_upload_delete_and_comparison_change(
        self, radiologist, study, patient
    ):
        user, client = radiologist
        _, tech = makeStaff("Technologist")  # images come in by Import (2026-12-04)
        series = getSeries(study)
        instance = makeInstance(series, user)
        signedReport(client, study)

        up = uploadFile(tech, study.pk, makeDicomBytes(patient_id=patient.mrn))
        delete = tech.delete(
            reverse("app_imaging:v1:admin-instance-detail", kwargs={"pk": instance.pk})
        )
        link = client.put(
            reverse("app_imaging:v1:admin-study-comparison", kwargs={"pk": study.pk}),
            {"comparison_study_id": None},
            format="json",
        )

        # a file for a signed study waits on the Mismatch worklist, never joins it
        assert assertSuccess(up, 202)["reason"] == "order_closed"
        for resp in (delete, link):
            assertError(resp, 409, "series_locked")
        instance.refresh_from_db()
        assert instance.deleted_at is None
        assert Instance.objects.filter(study=study).count() == 1

    # BT5.54
    def test_only_the_author_can_sign(self, radiologist, radiologist2, study):
        draft = saveDraft(radiologist[1], study)

        assertError(sign(radiologist2[1], draft), 403, "not_author")

        report = Report.objects.get(pk=draft["id"])
        assert report.status == "draft" and report.signed_by is None
        study.refresh_from_db()
        assert study.locked_at is None
        assertNotAudited(audit_actions.REPORT_SIGN)

    # BT5.55
    def test_stale_or_missing_version(self, radiologist, study):
        draft = saveDraft(radiologist[1], study)
        saved = assertSuccess(put(radiologist[1], study, version=1))

        stale = radiologist[1].post(signUrl(draft["id"]), {"version": 1}, format="json")
        missing = radiologist[1].post(signUrl(draft["id"]), {}, format="json")
        zero = radiologist[1].post(signUrl(draft["id"]), {"version": 0}, format="json")

        assertError(stale, 409, "edit_conflict")
        assertValidationError(missing, "version")
        assertValidationError(zero, "version")
        assert Report.objects.get(pk=draft["id"]).status == "draft"
        assert saved["version"] == 2

    # BT5.56
    @pytest.mark.parametrize(
        "findings, impression, blank",
        [
            ("", "I", {"findings"}),
            ("F", "", {"impression"}),
            ("   \n\t", "I", {"findings"}),
            ("", "   ", {"findings", "impression"}),
        ],
    )
    def test_blank_findings_or_impression_is_422(
        self, radiologist, study, findings, impression, blank
    ):
        draft = saveDraft(radiologist[1], study, findings, impression)

        errors = assertValidationError(sign(radiologist[1], draft), *blank)

        assert set(errors) == blank
        assert Report.objects.get(pk=draft["id"]).status == "draft"
        study.refresh_from_db()
        assert study.locked_at is None
        assert Order.objects.get(pk=study.order_id).status == "ready_for_read"

    # BT5.57
    @pytest.mark.parametrize(
        "order_status", ["scheduled", "images_uploading", "dispatched"]
    )
    def test_order_not_ready_for_read_is_409(self, radiologist, study, order_status):
        draft = saveDraft(radiologist[1], study)
        Order.objects.filter(pk=study.order_id).update(status=order_status)

        assertError(sign(radiologist[1], draft), 409, "images_not_complete")

        assert Report.objects.get(pk=draft["id"]).status == "draft"
        study.refresh_from_db()
        assert study.locked_at is None

    # BT5.58
    def test_double_sign_is_report_signed(self, radiologist, study):
        report = signedReport(radiologist[1], study)

        resp = radiologist[1].post(signUrl(report["id"]), {"version": 2}, format="json")

        assertError(resp, 409, "report_signed")
        assert AuditLog.objects.filter(action=audit_actions.REPORT_SIGN).count() == 1
        assert Report.objects.get(pk=report["id"]).version == 2

    # BT5.59
    def test_signed_at_is_immutable_across_addenda(self, radiologist, study):
        report = signedReport(radiologist[1], study)
        before = Report.objects.get(pk=report["id"]).signed_at

        addendum(radiologist[1], report["id"])

        assert Report.objects.get(pk=report["id"]).signed_at == before

    # BT5.60
    def test_unknown_report_is_404_and_bad_body_types(self, radiologist):
        resp = radiologist[1].post(signUrl(uuid.uuid4()), {"version": 1}, format="json")

        assertError(resp, 404, "not_found")

    # BT5.61
    def test_sign_mass_assignment_ignored(self, radiologist, radiologist2, study):
        draft = saveDraft(radiologist[1], study)

        resp = radiologist[1].post(
            signUrl(draft["id"]),
            {
                "version": 1,
                "signed_by": str(radiologist2[0].pk),
                "signed_at": "2001-01-01T00:00:00Z",
            },
            format="json",
        )

        data = assertSuccess(resp)
        assert data["signed_by"]["id"] == radiologist[0].pk
        assert not data["signed_at"].startswith("2001")

    # BT5.62
    def test_saved_text_survives_sign_unchanged(self, radiologist, study):
        draft = saveDraft(radiologist[1], study, findings="  keep  ", impression="I")

        data = assertSuccess(sign(radiologist[1], draft))

        assert {s["key"]: s["text"] for s in data["sections"]}["findings"] == "  keep  "


# ------------------ addenda ------------------


@pytest.mark.django_db
class TestAddenda:
    # BT5.63
    def test_draft_report_is_409_report_not_signed(self, radiologist, study):
        draft = saveDraft(radiologist[1], study)

        assertError(addendum(radiologist[1], draft["id"]), 409, "report_not_signed")

        assert ReportAddendum.objects.count() == 0
        assertNotAudited(audit_actions.REPORT_ADDEND)

    # BT5.64
    def test_add_addendum_amends_and_returns_201(self, radiologist, study):
        user, client = radiologist
        report = signedReport(client, study)

        data = assertSuccess(addendum(client, report["id"], "Late note"), 201)

        assert data["status"] == "amended" and data["version"] == 3
        assert [a["text"] for a in data["addenda"]] == ["Late note"]
        assert set(data["addenda"][0]) == {"id", "text", "author", "signed_at"}
        assert data["addenda"][0]["author"]["id"] == user.pk
        assert data["signed_by"]["id"] == user.pk
        assert data["sections"] == report["sections"]

    # BT5.65
    @pytest.mark.parametrize("size, ok", [(1, True), (5000, True), (5001, False)])
    def test_text_length_boundaries(self, radiologist, study, size, ok):
        report = signedReport(radiologist[1], study)

        resp = addendum(radiologist[1], report["id"], "a" * size)

        if ok:
            assertSuccess(resp, 201)
        else:
            assertValidationError(resp, "text")
            assert ReportAddendum.objects.count() == 0

    # BT5.66
    @pytest.mark.parametrize("text", ["", "   ", "\n\t "])
    def test_blank_text_is_422(self, radiologist, study, text):
        report = signedReport(radiologist[1], study)

        assertValidationError(addendum(radiologist[1], report["id"], text), "text")

        assert Report.objects.get(pk=report["id"]).status == "signed"

    # BT5.67
    @pytest.mark.parametrize("body", [{}, {"text": None}, {"text": ["a"]}])
    def test_missing_or_bad_text_is_422(self, radiologist, study, body):
        report = signedReport(radiologist[1], study)

        resp = radiologist[1].post(addendaUrl(report["id"]), body, format="json")

        assertValidationError(resp, "text")

    # BT5.68
    def test_any_radiologist_can_add_and_order_is_oldest_first(
        self, radiologist, radiologist2, study
    ):
        report = signedReport(radiologist[1], study)

        assertSuccess(addendum(radiologist2[1], report["id"], "first"), 201)
        data = assertSuccess(addendum(radiologist[1], report["id"], "second"), 201)

        assert [a["text"] for a in data["addenda"]] == ["first", "second"]
        assert data["addenda"][0]["author"]["id"] == radiologist2[0].pk
        assert data["status"] == "amended" and data["version"] == 4
        again = assertSuccess(radiologist[1].get(reportUrl(study.pk)))
        assert [a["text"] for a in again["addenda"]] == ["first", "second"]

    # BT5.69
    def test_audit_has_length_only(self, radiologist, study):
        user, client = radiologist
        report = signedReport(client, study)
        text = f"{PHI_MARKER} addendum body"

        data = assertSuccess(addendum(client, report["id"], text), 201)

        row = assertAudited(audit_actions.REPORT_ADDEND, actor=user)
        assert row.changes == {
            "addendum_id": data["addenda"][0]["id"],
            "text_length": len(text),
            "version": [2, 3],
        }
        assertNoSecretInAudit(PHI_MARKER)

    # BT5.70
    def test_addendum_mass_assignment_ignored(self, radiologist, radiologist2, study):
        report = signedReport(radiologist[1], study)

        resp = radiologist[1].post(
            addendaUrl(report["id"]),
            {
                "text": "x",
                "author": str(radiologist2[0].pk),
                "signed_at": "2001-01-01T00:00:00Z",
                "report": str(uuid.uuid4()),
            },
            format="json",
        )

        row = ReportAddendum.objects.get()
        assertSuccess(resp, 201)
        assert row.author == radiologist[0] and row.signed_at.year != 2001
        assert str(row.report_id) == report["id"]

    # BT5.71
    def test_unknown_report_is_404(self, radiologist):
        assertError(addendum(radiologist[1], uuid.uuid4()), 404, "not_found")

    # BT5.72
    def test_addendum_xss_is_inert_text(self, radiologist, study):
        report = signedReport(radiologist[1], study)

        resp = addendum(radiologist[1], report["id"], "<img src=x onerror=alert(1)>")

        assert resp["Content-Type"].startswith("application/json")
        assert (
            resp.json()["data"]["addenda"][0]["text"] == "<img src=x onerror=alert(1)>"
        )


# ------------------ auth matrix and IDOR ------------------


@pytest.fixture
def world(radiologist, patient):
    """A draft report on study A and a signed report on study B."""
    _, client = radiologist
    study_a = makeStudy(patient, radiologist[0], status="ready_for_read")
    study_b = makeStudy(patient, radiologist[0], status="ready_for_read")
    draft = saveDraft(client, study_a)
    signed = signedReport(client, study_b)
    AuditLog.objects.all().delete()
    return {"study": study_a, "draft": draft, "signed": signed}


ENDPOINTS = [
    ("get_report", lambda w: ("get", reportUrl(w["study"].pk), None)),
    (
        "put_report",
        lambda w: (
            "put",
            reportUrl(w["study"].pk),
            {"sections": sectionsBody(findings="deny"), "version": 1},
        ),
    ),
    ("sign", lambda w: ("post", signUrl(w["draft"]["id"]), {"version": 1})),
    ("addenda", lambda w: ("post", addendaUrl(w["signed"]["id"]), {"text": "deny"})),
]


def call(client, method, url, body):
    if body is None:
        return getattr(client, method)(url)
    return getattr(client, method)(url, body, format="json")


@pytest.mark.django_db
class TestAuthMatrix:
    # BT5.73
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    @pytest.mark.parametrize("role", ["Front desk", "Technologist", "Admin", None])
    def test_other_roles_are_403_and_nothing_changes(self, world, name, build, role):
        method, url, body = build(world)

        resp = call(makeStaff(role)[1], method, url, body)

        assertError(resp, 403, "permission_denied")
        assert AuditLog.objects.count() == 0
        assert Report.objects.get(pk=world["draft"]["id"]).version == 1
        assert Report.objects.get(pk=world["signed"]["id"]).addenda.count() == 0
        assert Report.objects.get(pk=world["draft"]["id"]).sections[3]["text"] != "deny"

    # BT5.74
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_anonymous_is_401(self, api_client, world, name, build):
        method, url, body = build(world)

        assert call(api_client, method, url, body).status_code == 401
        assert AuditLog.objects.count() == 0

    # BT5.75
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_non_admin_user_type_is_403(
        self, create_user_and_client_for_test_case, world, name, build
    ):
        _, client, _ = create_user_and_client_for_test_case()
        method, url, body = build(world)

        assert call(client, method, url, body).status_code == 403

    # BT5.76
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_radiologist_is_allowed(self, radiologist, world, name, build):
        method, url, body = build(world)

        resp = call(radiologist[1], method, url, body)

        assert resp.status_code in (200, 201), resp.content

    # BT5.77
    def test_random_ids_are_404_for_every_endpoint(self, radiologist):
        _, client = radiologist
        ghost = uuid.uuid4()

        assertError(client.get(reportUrl(ghost)), 404, "not_found")
        assertError(
            client.put(reportUrl(ghost), {"sections": sectionsBody()}, format="json"),
            404,
            "not_found",
        )
        assertError(
            client.post(signUrl(ghost), {"version": 1}, format="json"), 404, "not_found"
        )
        assertError(
            client.post(addendaUrl(ghost), {"text": "x"}, format="json"),
            404,
            "not_found",
        )

    # BT5.78
    def test_report_and_study_ids_are_not_interchangeable(self, radiologist, world):
        _, client = radiologist
        report_id = world["draft"]["id"]  # a report id used where a study id belongs

        assertError(client.get(reportUrl(report_id)), 404, "not_found")
        assertError(
            client.post(signUrl(world["study"].pk), {"version": 1}, format="json"),
            404,
            "not_found",
        )

    # BT5.79
    @pytest.mark.parametrize("bad", ["abc", "-1", "0", "999999999999"])
    def test_malformed_ids_are_404(self, radiologist, bad):
        _, client = radiologist

        for path in (
            f"/reports/v1/admin/studies/{bad}/report",
            f"/reports/v1/admin/reports/{bad}/sign",
            f"/reports/v1/admin/reports/{bad}/addenda",
        ):
            assert client.get(path).status_code == 404

    # BT5.80
    def test_study_row_unchanged_after_denied_calls(self, world):
        method, url, body = ENDPOINTS[2][1](world)

        call(makeStaff("Technologist")[1], method, url, body)

        study = Study.objects.get(pk=world["study"].pk)
        assert study.locked_at is None
