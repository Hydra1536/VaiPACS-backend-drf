"""Series list / viewer manifest and delete of instances (the study upload is gone:
images come in by Import only)."""

import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNotAudited
from app_imaging.models import Instance
from app_imaging.test_utils import (
    getSeries,
    makeDicomBytes,
    makeInstance,
    makeStudy,
    storedFileNames,
    uploadFile,
)
from app_ris.models import Order
from app_ris.test_utils import makeStaff
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)


def listUrl(series_id):
    return reverse("app_imaging:v1:admin-series-instances", kwargs={"pk": series_id})


def deleteUrl(pk):
    return reverse("app_imaging:v1:admin-instance-detail", kwargs={"pk": pk})


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def series(study):
    return getSeries(study)


def orderOf(study):
    return Order.objects.get(pk=study.order_id)


def markComplete(study, user):
    """The complete view's writes (its expected-series rule is tested there)."""
    Order.objects.filter(pk=study.order_id).update(status="ready_for_read", version=2)
    type(study).objects.filter(pk=study.pk).update(
        completed_at=timezone.now(), completed_by=user
    )


@pytest.mark.django_db
class TestStudyUploadIsGone:
    # 2026-12-04: a case comes in by Import only (import_views_tests.py)
    @pytest.mark.parametrize("role", ["Technologist", "Front desk", "Admin"])
    def test_study_and_series_upload_routes_store_nothing(self, series, role):
        _, client = makeStaff(role)
        body = {"file": SimpleUploadedFile("a.dcm", makeDicomBytes())}

        study_post = client.post(
            f"/imaging/v1/admin/studies/{series.study_id}/instances",
            body,
            format="multipart",
        )
        series_post = client.post(listUrl(series.pk), body, format="multipart")

        assert study_post.status_code == 404
        assert series_post.status_code in (403, 405)
        assert not Instance.objects.exists() and storedFileNames() == []
        assertNotAudited(audit_actions.INSTANCE_UPLOAD)


@pytest.mark.django_db
class TestSeriesList:
    # BT2.109
    def test_plain_list_has_every_live_status_in_sort_order_and_is_not_audited(
        self, tech, series
    ):
        user, client = tech
        makeInstance(series, user, sort_key=3)
        makeInstance(series, user, status="processing", sort_key=1)
        makeInstance(
            series,
            user,
            status="rejected",
            sort_key=2,
            reject_reason="duplicate_instance",
        )
        makeInstance(series, user, sort_key=0, deleted_at=timezone.now())

        rows = assertPaginated(client.get(listUrl(series.pk)))

        assert [(r["sort_key"], r["status"]) for r in rows] == [
            (1, "processing"), (2, "rejected"), (3, "ready"),
        ]  # fmt: skip
        assert rows[1]["reject_reason"] == "duplicate_instance"
        assertNotAudited(audit_actions.SERIES_VIEW)

    # BT2.110
    def test_item_exposes_only_the_documented_fields(self, tech, series):
        makeInstance(series, tech[0])

        row = assertPaginated(tech[1].get(listUrl(series.pk)))[0]

        assert set(row) == {
            "id", "status", "reject_reason", "instance_number", "sort_key", "rows", "columns",
            "frames", "window_center", "window_width",
            "pixel_spacing_row_mm", "pixel_spacing_col_mm", "image_position_patient",
            "image_orientation_patient", "frame_of_reference_uid", "burned_in", "created_at",
        }  # fmt: skip

    # BT2.111
    def test_status_filter_and_invalid_status(self, tech, series):
        user, client = tech
        makeInstance(series, user)
        makeInstance(series, user, status="rejected", reject_reason="invalid_dicom")

        rows = assertPaginated(client.get(listUrl(series.pk), {"status": "rejected"}))

        assert [r["status"] for r in rows] == ["rejected"]
        assertValidationError(
            client.get(listUrl(series.pk), {"status": "nope' OR '1'='1"}), "status"
        )

    # BT2.112
    def test_other_series_instances_never_appear(self, tech, study, series):
        user, client = tech
        mine = makeInstance(series, user)
        makeInstance(getSeries(study, "edema"), user)

        rows = assertPaginated(client.get(listUrl(series.pk)))

        assert [r["id"] for r in rows] == [str(mine.pk)]

    # BT2.113
    def test_unknown_series_404(self, tech):
        assertError(tech[1].get(listUrl(uuid.uuid4())), 404, "not_found")

    # BT2.114
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Technologist", 200),
            ("Radiologist", 200),
            ("Front desk", 200),
            ("Admin", 403),
            (None, 403),
        ],
    )
    def test_role_matrix(self, series, role, expected):
        _, client = makeStaff(role)

        assert client.get(listUrl(series.pk)).status_code == expected
        assert (
            client.get(listUrl(series.pk), {"fields": "viewer"}).status_code == expected
        )
        assert AuditLog.objects.filter(action="series.view").count() == (
            1 if expected == 200 else 0
        )

    # BT2.115
    def test_anonymous_is_401(self, api_client, series):
        assert api_client.get(listUrl(series.pk)).status_code == 401


@pytest.mark.django_db
class TestViewerManifest:
    # BT3.20
    def test_manifest_is_ready_only_sorted_with_geometry_and_audited_once(
        self, tech, series
    ):
        user, client = tech
        late = makeInstance(series, user, sort_key=20)
        early = makeInstance(series, user, sort_key=5)
        makeInstance(series, user, status="processing", sort_key=1)
        makeInstance(
            series, user, status="rejected", sort_key=2, reject_reason="invalid_dicom"
        )
        makeInstance(series, user, sort_key=3, deleted_at=timezone.now())

        rows = assertPaginated(client.get(listUrl(series.pk), {"fields": "viewer"}))

        assert [r["id"] for r in rows] == [str(early.pk), str(late.pk)]
        assert rows[0]["rows"] == 8 and rows[0]["columns"] == 8
        assert "pixel_spacing_row_mm" in rows[0] and "pixel_spacing_col_mm" in rows[0]
        row = assertAudited(audit_actions.SERIES_VIEW, actor=user, target=series)
        assert row.category == "read" and row.changes is None

    # BT3.21
    def test_viewer_ignores_status_filter(self, tech, series):
        user, client = tech
        makeInstance(series, user)
        makeInstance(series, user, status="rejected", reject_reason="invalid_dicom")

        rows = assertPaginated(
            client.get(listUrl(series.pk), {"fields": "viewer", "status": "rejected"})
        )

        assert [r["status"] for r in rows] == ["ready"]

    # BT3.22
    def test_each_open_is_audited_once_even_when_empty(self, tech, series):
        _, client = tech

        client.get(listUrl(series.pk), {"fields": "viewer"})
        client.get(listUrl(series.pk), {"fields": "viewer"})

        assert AuditLog.objects.filter(action=audit_actions.SERIES_VIEW).count() == 2

    # BT3.23
    @pytest.mark.parametrize(
        "params, field",
        [
            ({"fields": "everything"}, "fields"),
            ({"fields": "viewer", "page_size": "abc"}, "page_size"),
            ({"fields": "viewer", "page": "x"}, "page"),
            ({"fields": "../../etc"}, "fields"),
        ],
    )
    def test_invalid_params_are_422_and_not_audited(self, tech, series, params, field):
        assertValidationError(tech[1].get(listUrl(series.pk), params), field)

        assertNotAudited(audit_actions.SERIES_VIEW)

    # BT3.24
    def test_page_size_is_capped_at_1000(self, tech, series, study):
        user, client = tech
        Instance.objects.bulk_create(
            Instance(
                series=series, study=study, dicom_key=f"k/{n}", sha256="0" * 64, size_bytes=1,
                status="ready", sort_key=n, uploaded_by=user,
            )
            for n in range(1005)
        )  # fmt: skip

        default = client.get(listUrl(series.pk), {"fields": "viewer"}).json()
        huge = client.get(
            listUrl(series.pk), {"fields": "viewer", "page_size": 10**9}
        ).json()
        second = client.get(listUrl(series.pk), {"fields": "viewer", "page": 2}).json()

        assert default["count"] == 1005 and len(default["results"]) == 1000
        assert len(huge["results"]) == 1000 and huge["next"] is not None
        assert len(second["results"]) == 5 and second["next"] is None

    # BT3.25
    def test_page_beyond_the_last_is_404(self, tech, series):
        makeInstance(series, tech[0])

        assert (
            tech[1]
            .get(listUrl(series.pk), {"fields": "viewer", "page": 99})
            .status_code
            == 404
        )

    # BT3.26
    def test_query_count_does_not_grow_with_instances(self, tech, series):
        user, client = tech
        makeInstance(series, user)
        client.get(listUrl(series.pk), {"fields": "viewer"})
        with CaptureQueriesContext(connection) as few:
            client.get(listUrl(series.pk), {"fields": "viewer"})

        for number in range(2, 40):
            makeInstance(series, user, sort_key=number)
        with CaptureQueriesContext(connection) as many:
            client.get(listUrl(series.pk), {"fields": "viewer"})

        assert len(many) == len(few)

    # BT3.27
    def test_manifest_never_lists_storage_keys_or_hashes(self, tech, series):
        makeInstance(series, tech[0])

        body = tech[1].get(listUrl(series.pk), {"fields": "viewer"}).content.decode()

        for needle in (
            "dicom_key",
            "png_key",
            "thumb_key",
            "sha256",
            ".dcm",
            "studies/",
            "sop_instance_uid",
        ):
            assert needle not in body


@pytest.mark.django_db
class TestDelete:
    # BT2.124
    def test_delete_is_soft_and_audited(self, tech, series, study):
        user, client = tech
        instance = makeInstance(series, user)

        resp = client.delete(deleteUrl(instance.pk))

        assert resp.status_code == 204 and resp.content == b""
        instance.refresh_from_db()
        assert instance.deleted_at is not None
        from django.core.files.storage import default_storage

        assert default_storage.exists(instance.thumb_key) and default_storage.exists(
            instance.dicom_key
        )
        row = assertAudited(
            audit_actions.INSTANCE_DELETE,
            actor=user,
            target=instance,
            changes={"deleted": [False, True]},
        )
        assert row.category == "write"
        assert assertPaginated(client.get(listUrl(series.pk))) == []
        assert Instance.objects.count() == 1

    # BT2.125
    def test_deleting_the_last_ready_image_reopens_a_complete_study(
        self, tech, series, study
    ):
        user, client = tech
        instance = makeInstance(series, user)
        markComplete(study, user)

        client.delete(deleteUrl(instance.pk))

        order = orderOf(study)
        study.refresh_from_db()
        assert order.status == "images_uploading" and order.version == 3
        assert study.completed_at is None and study.completed_by is None
        row = AuditLog.objects.get(action=audit_actions.INSTANCE_DELETE)
        assert row.changes == {
            "deleted": [False, True],
            "order_status": ["ready_for_read", "images_uploading"],
        }

    # BT2.126
    def test_deleting_one_of_many_keeps_the_study_complete(self, tech, series, study):
        user, client = tech
        makeInstance(series, user, sort_key=1)
        drop = makeInstance(series, user, sort_key=2)
        markComplete(study, user)

        client.delete(deleteUrl(drop.pk))

        study.refresh_from_db()
        assert (
            orderOf(study).status == "ready_for_read" and study.completed_at is not None
        )
        assert AuditLog.objects.get(action="instance.delete").changes == {
            "deleted": [False, True]
        }

    # BT2.127
    def test_deleting_a_rejected_image_of_a_complete_study_changes_nothing_else(
        self, tech, series, study
    ):
        user, client = tech
        makeInstance(series, user)
        junk = makeInstance(
            series, user, status="rejected", reject_reason="invalid_dicom"
        )
        Order.objects.filter(pk=study.order_id).update(status="ready_for_read")

        assert client.delete(deleteUrl(junk.pk)).status_code == 204

        assert orderOf(study).status == "ready_for_read"

    # BT2.128
    def test_delete_when_scheduled_leaves_order_status(self, tech, series, study):
        instance = makeInstance(series, tech[0])

        tech[1].delete(deleteUrl(instance.pk))

        assert orderOf(study).status == "scheduled" and orderOf(study).version == 1

    # BT2.129
    def test_delete_twice_second_is_404(self, tech, series):
        instance = makeInstance(series, tech[0])
        tech[1].delete(deleteUrl(instance.pk))

        assertError(tech[1].delete(deleteUrl(instance.pk)), 404, "not_found")

        assert AuditLog.objects.filter(action="instance.delete").count() == 1

    # BT2.130
    def test_cancelled_and_locked_are_409_and_instance_stays(self, tech, series, study):
        instance = makeInstance(series, tech[0])
        Order.objects.filter(pk=study.order_id).update(status="cancelled")
        assertError(tech[1].delete(deleteUrl(instance.pk)), 409, "order_cancelled")
        Order.objects.filter(pk=study.order_id).update(status="scheduled")
        type(study).objects.filter(pk=study.pk).update(locked_at=timezone.now())
        assertError(tech[1].delete(deleteUrl(instance.pk)), 409, "series_locked")

        instance.refresh_from_db()
        assert instance.deleted_at is None
        assertNotAudited(audit_actions.INSTANCE_DELETE)

    # BT2.131
    def test_unknown_and_malformed_ids_are_404(self, tech):
        assertError(tech[1].delete(deleteUrl(uuid.uuid4())), 404, "not_found")
        assert (
            tech[1].delete("/imaging/v1/admin/instances/not-a-uuid").status_code == 404
        )

    # BT2.132
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Technologist", 204),
            ("Radiologist", 403),
            ("Front desk", 204),
            ("Admin", 403),
            (None, 403),
        ],
    )
    def test_role_matrix(self, series, tech, role, expected):
        instance = makeInstance(series, tech[0])
        _, client = makeStaff(role)

        assert client.delete(deleteUrl(instance.pk)).status_code == expected

        instance.refresh_from_db()
        assert (instance.deleted_at is not None) == (expected == 204)

    # BT2.133
    def test_anonymous_is_401(self, api_client, series, tech):
        instance = makeInstance(series, tech[0])

        assert api_client.delete(deleteUrl(instance.pk)).status_code == 401

    # BT2.134
    def test_wrong_methods_are_405(self, tech, series):
        instance = makeInstance(series, tech[0])

        for method in ("get", "put", "patch", "post"):
            assert getattr(tech[1], method)(deleteUrl(instance.pk)).status_code == 405

    # BT2.135
    def test_deleted_bytes_can_be_uploaded_again(
        self, tech, patient, series, django_capture_on_commit_callbacks
    ):
        content = makeDicomBytes(patient_id=patient.mrn)
        with django_capture_on_commit_callbacks(execute=True):
            first = assertSuccess(uploadFile(tech[1], series.study_id, content), 202)
        tech[1].delete(deleteUrl(first["instance_id"]))

        with django_capture_on_commit_callbacks(execute=True):
            assertSuccess(uploadFile(tech[1], series.study_id, content), 202)

        live = Instance.objects.filter(deleted_at__isnull=True)
        assert [i.status for i in live] == ["ready"]
