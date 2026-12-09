"""DICOM and thumbnail endpoints (the full-size PNG endpoint is gone)."""

import logging
import uuid

import pytest
from django.core.files.storage import default_storage
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNotAudited
from app_imaging.test_utils import getSeries, makeInstance, makeStudy
from app_ris.test_utils import makeStaff
from utils_common.test_utils import assertError

KINDS = ["dicom", "thumbnail"]
CONTENT_TYPES = {"dicom": "application/dicom", "thumbnail": "image/png"}
KEY_FIELDS = {"dicom": "dicom_key", "thumbnail": "thumb_key"}
# auth user (1) + the user's and group permissions (2) + the instance lookup (1)
MAX_QUERIES = 4


def imageUrl(kind, pk):
    return reverse(f"app_imaging:v1:admin-instance-{kind}", kwargs={"pk": pk})


def body(resp):
    return b"".join(resp.streaming_content)


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def instance(tech, study):
    return makeInstance(getSeries(study), tech[0])


@pytest.mark.django_db
@pytest.mark.parametrize("kind", KINDS)
class TestImageEndpoints:
    # BT3.1
    def test_returns_the_stored_bytes_with_safe_headers(self, tech, instance, kind):
        resp = tech[1].get(imageUrl(kind, instance.pk))

        assert resp.status_code == 200
        expected = instance.dicom_bytes if kind == "dicom" else instance.thumb_bytes
        assert body(resp) == expected
        assert resp["Content-Type"] == CONTENT_TYPES[kind]
        assert "no-store" in resp["Cache-Control"]
        assert resp["X-Content-Type-Options"] == "nosniff"

    # BT3.2
    def test_radiologist_can_read_too(self, radiologist, instance, kind):
        assert radiologist[1].get(imageUrl(kind, instance.pk)).status_code == 200

    # BT3.3
    def test_image_accept_header_does_not_cause_406(self, tech, instance, kind):
        for accept in ("image/png", "image/*", "application/json", "text/html", "*/*"):
            resp = tech[1].get(imageUrl(kind, instance.pk), HTTP_ACCEPT=accept)
            assert resp.status_code == 200, accept

    # BT3.4
    @pytest.mark.parametrize("status", ["processing", "rejected"])
    def test_not_ready_is_404(self, tech, study, kind, status):
        row = makeInstance(getSeries(study), tech[0], status=status, reject_reason=None)

        assertError(tech[1].get(imageUrl(kind, row.pk)), 404, "not_found")

    # BT3.5
    def test_deleted_is_404(self, tech, instance, kind):
        type(instance).objects.filter(pk=instance.pk).update(deleted_at=timezone.now())

        assertError(tech[1].get(imageUrl(kind, instance.pk)), 404, "not_found")

    # BT3.6
    def test_unknown_id_is_404(self, tech, kind):
        assertError(tech[1].get(imageUrl(kind, uuid.uuid4())), 404, "not_found")

    # BT3.7
    @pytest.mark.parametrize(
        "bad",
        [
            "not-a-uuid",
            "..",
            "..%2F..%2Fetc%2Fpasswd",
            "..%5C..%5Cwindows",
            "%00",
            "1",
            "-1",
        ],
    )
    def test_non_uuid_ids_and_traversal_are_404(self, tech, kind, bad):
        resp = tech[1].get(f"/imaging/v1/admin/instances/{bad}/{kind}")

        assert resp.status_code == 404
        assert resp.get("Content-Type", "").split(";")[0] != CONTENT_TYPES[kind]

    # BT3.8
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
    def test_role_matrix(self, instance, kind, role, expected):
        _, client = makeStaff(role)

        resp = client.get(imageUrl(kind, instance.pk))

        assert resp.status_code == expected
        if expected == 403:
            assert resp.get("Content-Type", "").split(";")[0] != CONTENT_TYPES[kind]
            assertNotAudited(audit_actions.SERIES_DICOM_VIEW)

    # BT3.9
    def test_anonymous_and_bad_token_are_401(self, api_client, instance, kind):
        assert api_client.get(imageUrl(kind, instance.pk)).status_code == 401
        api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
        assert api_client.get(imageUrl(kind, instance.pk)).status_code == 401

    # BT3.10
    def test_query_count_is_small_and_constant(self, tech, study, instance, kind):
        user, client = tech
        client.get(imageUrl(kind, instance.pk))  # warm (and the one dicom audit row)
        with CaptureQueriesContext(connection) as first:
            client.get(imageUrl(kind, instance.pk))
        for number in range(2, 12):
            makeInstance(getSeries(study), user, sort_key=number)
        with CaptureQueriesContext(connection) as later:
            client.get(imageUrl(kind, instance.pk))

        assert len(first) <= MAX_QUERIES
        assert len(later) == len(first)

    # BT3.12
    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    def test_write_methods_are_405(self, tech, instance, kind, method):
        assert getattr(tech[1], method)(imageUrl(kind, instance.pk)).status_code == 405

    # BT3.13
    def test_missing_file_is_404_not_500_and_log_has_no_phi(
        self, tech, instance, kind, caplog
    ):
        default_storage.delete(getattr(instance, KEY_FIELDS[kind]))

        with caplog.at_level(logging.ERROR):
            resp = tech[1].get(imageUrl(kind, instance.pk))

        assertError(resp, 404, "not_found")
        assert str(instance.pk) in caplog.text
        assert "ZZNAMEMARKER" not in caplog.text

    # BT3.14
    def test_empty_key_is_404(self, tech, instance, kind):
        type(instance).objects.filter(pk=instance.pk).update(**{KEY_FIELDS[kind]: ""})

        assertError(tech[1].get(imageUrl(kind, instance.pk)), 404, "not_found")


@pytest.mark.django_db
class TestAudit:
    # BT3.11
    def test_thumbnail_reads_are_not_audited(self, tech, instance):
        tech[1].get(imageUrl("thumbnail", instance.pk))

        assert AuditLog.objects.count() == 0

    def test_dicom_read_is_audited_once_per_user_series_and_window(
        self, tech, radiologist, study, instance
    ):
        user, client = tech
        other = makeInstance(getSeries(study), user, sort_key=2)
        client.get(imageUrl("dicom", instance.pk))
        client.get(imageUrl("dicom", other.pk))  # same series: no second row
        radiologist[1].get(imageUrl("dicom", instance.pk))  # another user: a row
        client.get(imageUrl("dicom", makeInstance(getSeries(study, "edema"), user).pk))

        rows = AuditLog.objects.filter(action=audit_actions.SERIES_DICOM_VIEW)
        assert rows.count() == 3
        row = rows.get(actor=radiologist[0])
        assert (row.target_type, row.target_id) == (
            "app_imaging.series",
            str(instance.series_id),
        )
        assert row.category == "read" and row.changes is None

    def test_first_dicom_read_row(self, tech, instance):
        tech[1].get(imageUrl("dicom", instance.pk))

        assertAudited(
            audit_actions.SERIES_DICOM_VIEW, actor=tech[0], target=instance.series
        )

    def test_not_found_is_not_audited(self, tech, study):
        row = makeInstance(getSeries(study), tech[0], status="processing")

        tech[1].get(imageUrl("dicom", row.pk))

        assertNotAudited(audit_actions.SERIES_DICOM_VIEW)


@pytest.mark.django_db
class TestOnlyTheDicomRouteServesTheFile:
    # BT3.15
    def test_no_other_route_or_name_exposes_the_stored_file(self):
        from app_imaging.v1_api.urls import urlpatterns

        assert urlpatterns
        dicom_routes = [p for p in urlpatterns if "dicom" in str(p.pattern)]
        assert [str(p.pattern) for p in dicom_routes] == [
            "admin/instances/<uuid:pk>/dicom"
        ]
        for pattern in urlpatterns:
            text = str(pattern.pattern)
            assert not any(
                word in text for word in ("dcm", "original", "download", "raw", "file")
            ), text

    # BT3.16
    @pytest.mark.parametrize(
        "suffix",
        [
            "download",
            "original",
            "dcm",
            "file",
            "image",
            "image.dcm",
            "image/../..",
            "raw",
        ],
    )
    def test_guessed_download_paths_are_404(self, tech, instance, suffix):
        resp = tech[1].get(f"/imaging/v1/admin/instances/{instance.pk}/{suffix}")

        assert resp.status_code == 404

    # BT3.17
    def test_dicom_bytes_are_part_10(self, tech, instance):
        data = body(tech[1].get(imageUrl("dicom", instance.pk)))

        assert data[128:132] == b"DICM"

    # BT3.18
    def test_thumbnail_content_type_stays_png_even_if_the_row_points_at_the_dcm_key(
        self, tech, instance
    ):
        # defence in depth: a bad row can't make the endpoint label bytes as anything else
        type(instance).objects.filter(pk=instance.pk).update(
            thumb_key=instance.dicom_key
        )

        resp = tech[1].get(imageUrl("thumbnail", instance.pk))

        assert (
            resp["Content-Type"] == "image/png"
            and resp["X-Content-Type-Options"] == "nosniff"
        )

    # BT3.19
    def test_instance_of_study_a_is_not_under_study_b_series(
        self, tech, patient, study, instance
    ):
        from app_imaging.v1_api.tests.instances_views_tests import listUrl

        other = makeStudy(patient, tech[0])
        other_series = getSeries(other)

        resp = tech[1].get(listUrl(other_series.pk), {"fields": "viewer"})

        assert resp.status_code == 200 and resp.json()["results"] == []
        assert str(instance.pk) not in resp.content.decode()
