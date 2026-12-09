"""Study overview, complete/reopen, prior studies and the comparison link."""

import uuid
from datetime import date
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNotAudited
from app_auth.enums import UserTypeEnum
from app_imaging.enums import SeriesSlotEnum
from app_imaging.test_utils import getSeries, makeInstance, makeStudy
from app_imaging.utils import lockStudy
from app_ris.enums import OrderStatusEnum
from app_ris.models import Order
from app_ris.test_utils import makePatient
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)


def url(name, pk):
    return reverse(f"app_imaging:v1:admin-study-{name}", kwargs={"pk": pk})


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def ready_study(tech, study):
    """One ready image in each expected (tagged) series: Complete can pass."""
    for series in study.series.all():
        makeInstance(series, tech[0])
    return study


def orderOf(study):
    return Order.objects.get(pk=study.order_id)


OVERVIEW_KEYS = {
    "id",
    "order_id",
    "order_version",
    "order_status",
    "priority",
    "accession_number",
    "ris_number",
    "procedure",
    "procedure_label",
    "patient",
    "locked",
    "completed",
    "completed_at",
    "comparison_study",
    "series",
    "expected_series",
}
SERIES_KEYS = {
    "id",
    "series_instance_uid",
    "description",
    "modality",
    "series_number",
    "slot",
    "slot_label",
    "display_order",
    "ready_count",
    "processing_count",
    "rejected_count",
    "thumbnail_instance_id",
}


@pytest.mark.django_db
class TestOverview:
    # BT2.16
    def test_overview_shape_and_counts(self, tech, patient, study):
        user, client = tech
        stroke = getSeries(study)
        ready = [makeInstance(stroke, user, sort_key=n) for n in (3, 1, 2)]
        makeInstance(stroke, user, status="processing", sort_key=4)
        makeInstance(
            stroke, user, status="rejected", sort_key=5, reject_reason="invalid_dicom"
        )
        makeInstance(stroke, user, sort_key=6, deleted_at=timezone.now())

        data = assertSuccess(client.get(url("detail", study.pk)))

        assert set(data) == OVERVIEW_KEYS
        assert data["id"] == str(study.pk) and data["order_id"] == str(study.order_id)
        assert data["order_status"] == "scheduled" and data["order_version"] == 1
        assert data["accession_number"] == study.order.accession_number
        assert set(data["patient"]) == {
            "id", "mrn", "first_name", "last_name", "sex", "age_band",
        }  # fmt: skip
        assert data["patient"]["id"] == str(patient.pk)
        assert data["patient"]["mrn"] == patient.mrn
        assert data["patient"]["sex"] == patient.sex
        assert data["patient"]["age_band"].startswith("Age ")
        assert (data["locked"], data["completed"], data["completed_at"]) == (
            False,
            False,
            None,
        )
        assert data["comparison_study"] is None
        assert [s["display_order"] for s in data["series"]] == [1, 2, 3, 4, 5, 6]
        assert [s["slot"] for s in data["series"]] == SeriesSlotEnum.getValues()
        first = data["series"][0]
        assert set(first) == SERIES_KEYS and first["slot_label"] == "AX DWI and ADC"
        assert first["series_instance_uid"] == stroke.series_instance_uid
        assert data["expected_series"] == [
            {"slot": s.slot, "label": s.description, "series_id": str(s.pk)}
            for s in study.series.order_by("display_order")
        ]
        assert (
            first["ready_count"],
            first["processing_count"],
            first["rejected_count"],
        ) == (3, 1, 1)
        # middle of the 3 ready images in sort order (sort_key 1, 2, 3) is sort_key 2
        middle = next(i for i in ready if i.sort_key == 2)
        assert first["thumbnail_instance_id"] == str(middle.pk)
        for other in data["series"][1:]:
            assert other["thumbnail_instance_id"] is None and other["ready_count"] == 0

    # BT2.17
    def test_even_count_thumbnail_is_the_upper_middle(self, tech, study):
        user, client = tech
        images = [
            makeInstance(getSeries(study), user, sort_key=n) for n in (1, 2, 3, 4)
        ]

        data = assertSuccess(client.get(url("detail", study.pk)))

        assert data["series"][0]["thumbnail_instance_id"] == str(
            images[2].pk
        )  # len // 2

    # BT2.18
    def test_overview_shows_comparison_summary(self, radiologist, patient):
        user, client = radiologist
        prior = makeStudy(patient, user, day=date(2026, 1, 1))
        makeInstance(getSeries(prior), user)
        current = makeStudy(patient, user, day=date(2026, 2, 1))
        type(current).objects.filter(pk=current.pk).update(comparison_study=prior)

        data = assertSuccess(client.get(url("detail", current.pk)))

        assert data["comparison_study"] == {
            "id": str(prior.pk),
            "exam_date": "2026-01-01",
            "accession_number": prior.order.accession_number,
            "ready_count": 1,
        }

    # BT2.19
    def test_overview_is_audited_once_per_window(self, tech, study):
        user, client = tech

        client.get(url("detail", study.pk))
        row = assertAudited(audit_actions.STUDY_VIEW, actor=user, target=study)

        assert row.category == "read" and row.target_repr == str(study.pk)
        # repeat reads inside the 5-minute window (page polling) add no more rows
        client.get(url("detail", study.pk))
        assert AuditLog.objects.filter(action=audit_actions.STUDY_VIEW).count() == 1

    # BT2.20
    def test_query_count_does_not_grow_with_instances(self, tech, study):
        user, client = tech
        makeInstance(getSeries(study), user)
        client.get(url("detail", study.pk))  # warm caches (content types, permissions)
        with CaptureQueriesContext(connection) as few:
            client.get(url("detail", study.pk))

        for number in range(2, 26):
            makeInstance(
                getSeries(study, "edema" if number % 2 else "stroke"),
                user,
                sort_key=number,
            )
        with CaptureQueriesContext(connection) as many:
            client.get(url("detail", study.pk))

        assert len(many) == len(few)

    # BT2.21
    def test_unknown_study_404_and_not_audited(self, tech):
        _, client = tech

        assertError(client.get(url("detail", uuid.uuid4())), 404, "not_found")

        assertNotAudited(audit_actions.STUDY_VIEW)

    # BT2.22
    @pytest.mark.parametrize("bad", ["not-a-uuid", "..%2F..%2Fetc%2Fpasswd", "1", "0"])
    def test_non_uuid_path_is_404(self, tech, bad):
        _, client = tech

        resp = client.get(f"/imaging/v1/admin/studies/{bad}")

        assert resp.status_code == 404


# 2026-12-04: Front desk and Technologist manage the case; the radiologist reads it
MATRIX = [
    ("get", "detail", None, {"Technologist", "Radiologist", "Front desk"}),
    ("post", "complete", {}, {"Technologist", "Front desk"}),
    ("post", "reopen", {}, {"Technologist", "Front desk"}),
    ("get", "prior-studies", None, {"Radiologist"}),
    ("put", "comparison", {"comparison_study_id": None}, {"Radiologist"}),
]


@pytest.mark.django_db
class TestPermissionMatrix:
    # BT2.23
    @pytest.mark.parametrize(
        "method, name, body, allowed", MATRIX, ids=[m[1] for m in MATRIX]
    )
    @pytest.mark.parametrize(
        "role", ["Front desk", "Admin", "Technologist", "Radiologist", None]
    )
    def test_role_matrix(self, ready_study, method, name, body, allowed, role):
        from app_ris.test_utils import makeStaff

        _, client = makeStaff(role)
        target = url(name, ready_study.pk)

        resp = (
            getattr(client, method)(target, body, format="json")
            if body is not None
            else client.get(target)
        )

        if role in allowed:
            assert resp.status_code == 200, resp.content
        else:
            assert resp.status_code == 403, resp.content
            assert not AuditLog.objects.filter(action__startswith="study.").exists()
            assert orderOf(ready_study).status == "scheduled"

    # BT2.24
    @pytest.mark.parametrize(
        "method, name, body, allowed", MATRIX, ids=[m[1] for m in MATRIX]
    )
    def test_anonymous_is_401(
        self, api_client, ready_study, method, name, body, allowed
    ):
        resp = getattr(api_client, method)(
            url(name, ready_study.pk), body or {}, format="json"
        )

        assert resp.status_code == 401
        assert AuditLog.objects.count() == 0

    # BT2.25
    @pytest.mark.parametrize(
        "method, name, body, allowed", MATRIX, ids=[m[1] for m in MATRIX]
    )
    def test_non_admin_user_type_is_403(
        self,
        create_user_and_client_for_test_case,
        ready_study,
        method,
        name,
        body,
        allowed,
    ):
        _, client, _ = create_user_and_client_for_test_case(
            {"user_type": UserTypeEnum.NORM_USER.value}
        )

        resp = getattr(client, method)(
            url(name, ready_study.pk), body or {}, format="json"
        )

        assert resp.status_code == 403

    # BT2.26
    def test_role_removed_is_denied_on_next_request(self, tech, ready_study):
        user, client = tech
        assert client.get(url("detail", ready_study.pk)).status_code == 200

        user.groups.clear()

        assert client.get(url("detail", ready_study.pk)).status_code == 403


@pytest.mark.django_db
class TestComplete:
    # BT2.27
    def test_complete_happy_path(self, tech, ready_study):
        user, client = tech

        data = assertSuccess(
            client.post(url("complete", ready_study.pk), {}, format="json")
        )

        order = orderOf(ready_study)
        ready_study.refresh_from_db()
        assert order.status == "ready_for_read" and order.version == 2
        assert ready_study.completed_at is not None and ready_study.completed_by == user
        assert data["completed"] is True and data["order_status"] == "ready_for_read"
        assert data["order_version"] == 2 and set(data) == OVERVIEW_KEYS
        row = assertAudited(
            audit_actions.STUDY_COMPLETE,
            actor=user,
            target=ready_study,
            changes={"order_status": ["scheduled", "ready_for_read"]},
        )
        assert row.category == "write"

    # BT2.28
    def test_complete_from_images_uploading(self, tech, ready_study):
        _, client = tech
        Order.objects.filter(pk=ready_study.order_id).update(status="images_uploading")

        assertSuccess(client.post(url("complete", ready_study.pk), {}, format="json"))

        assert orderOf(ready_study).status == "ready_for_read"

    # BT2.29
    def test_complete_without_ready_image_is_422(self, tech, study):
        _, client = tech
        makeInstance(getSeries(study), tech[0], status="processing")
        makeInstance(
            getSeries(study), tech[0], status="rejected", reject_reason="invalid_dicom"
        )
        makeInstance(getSeries(study), tech[0], deleted_at=timezone.now())

        resp = client.post(url("complete", study.pk), {}, format="json")

        assertError(resp, 422, "nothing_to_complete")
        assert orderOf(study).status == "scheduled" and orderOf(study).version == 1
        assertNotAudited(audit_actions.STUDY_COMPLETE)

    def test_complete_with_an_expected_series_missing_is_409(self, tech, study):
        _, client = tech
        for series in study.series.exclude(slot__in=["hemorrhage", "vessels"]):
            makeInstance(series, tech[0])
        getSeries(study, "vessels").delete()  # untagged/absent counts as missing too

        resp = client.post(url("complete", study.pk), {}, format="json")

        body = resp.json()
        assert resp.status_code == 409 and body["code"] == "expected_series_missing"
        assert set(body) == {"msg", "code", "details"} and body["msg"]
        assert body["details"] == {"missing": ["AX SWAN", "AX T2"]}
        assert orderOf(study).status == "scheduled"
        assertNotAudited(audit_actions.STUDY_COMPLETE)

    # BT2.30
    def test_complete_twice_is_a_noop(self, tech, ready_study):
        _, client = tech
        client.post(url("complete", ready_study.pk), {}, format="json")
        ready_study.refresh_from_db()
        stamp = ready_study.completed_at

        data = assertSuccess(
            client.post(url("complete", ready_study.pk), {}, format="json")
        )

        ready_study.refresh_from_db()
        assert ready_study.completed_at == stamp
        assert orderOf(ready_study).version == 2 and data["order_version"] == 2
        assert AuditLog.objects.filter(action=audit_actions.STUDY_COMPLETE).count() == 1

    # BT2.31
    def test_stale_version_is_edit_conflict(self, tech, ready_study):
        _, client = tech

        resp = client.post(
            url("complete", ready_study.pk), {"version": 7}, format="json"
        )

        assertError(resp, 409, "edit_conflict")
        assert orderOf(ready_study).status == "scheduled"
        assertNotAudited(audit_actions.STUDY_COMPLETE)

    # BT2.32
    def test_current_version_is_accepted(self, tech, ready_study):
        _, client = tech

        assertSuccess(
            client.post(url("complete", ready_study.pk), {"version": 1}, format="json")
        )

        assert orderOf(ready_study).status == "ready_for_read"

    # BT2.33
    @pytest.mark.parametrize("version", [0, -1, "abc", "", [1], {"a": 1}, 1.5, True])
    def test_invalid_version_is_422(self, tech, ready_study, version):
        _, client = tech

        resp = client.post(
            url("complete", ready_study.pk), {"version": version}, format="json"
        )

        assertValidationError(resp, "version")
        assert orderOf(ready_study).status == "scheduled"

    # BT2.34
    def test_cancelled_order_is_409(self, tech, ready_study):
        _, client = tech
        Order.objects.filter(pk=ready_study.order_id).update(status="cancelled")

        assertError(
            client.post(url("complete", ready_study.pk), {}, format="json"),
            409,
            "order_cancelled",
        )

        assert orderOf(ready_study).status == "cancelled"

    # BT2.35
    def test_locked_study_is_409(self, tech, ready_study):
        _, client = tech
        type(ready_study).objects.filter(pk=ready_study.pk).update(
            locked_at=timezone.now()
        )

        assertError(
            client.post(url("complete", ready_study.pk), {}, format="json"),
            409,
            "series_locked",
        )

    # BT2.36
    def test_mass_assignment_is_ignored(self, tech, ready_study):
        user, client = tech
        body = {
            "status": "reported",
            "order_status": "dispatched",
            "completed_by": 99999,
            "completed_at": "2000-01-01T00:00:00Z",
            "locked_at": "2000-01-01T00:00:00Z",
            "comparison_study": str(uuid.uuid4()),
            "id": str(uuid.uuid4()),
        }

        assertSuccess(client.post(url("complete", ready_study.pk), body, format="json"))

        ready_study.refresh_from_db()
        assert orderOf(ready_study).status == "ready_for_read"
        assert (
            ready_study.completed_by == user and ready_study.completed_at.year != 2000
        )
        assert ready_study.locked_at is None and ready_study.comparison_study_id is None

    # BT2.37
    def test_unknown_study_is_404(self, tech):
        _, client = tech

        assertError(
            client.post(url("complete", uuid.uuid4()), {}, format="json"),
            404,
            "not_found",
        )

    # BT2.38
    def test_non_json_body_is_rejected_cleanly(self, tech, ready_study):
        _, client = tech

        resp = client.post(
            url("complete", ready_study.pk), "{broken", content_type="application/json"
        )

        assert resp.status_code in (400, 422)
        assert orderOf(ready_study).status == "scheduled"

    # BT2.39
    @pytest.mark.parametrize("action", ["complete", "reopen"])
    def test_status_changes_take_the_study_row_lock(self, tech, ready_study, action):
        # True thread concurrency needs Postgres; this proves the lock that serialises
        # concurrent calls (select_for_update inside lockStudy) is taken on this path.
        _, client = tech

        with mock.patch(
            "app_imaging.v1_api.views.studies_views.lockStudy", wraps=lockStudy
        ) as locked:
            client.post(url(action, ready_study.pk), {}, format="json")

        locked.assert_called_once_with(ready_study.pk)


@pytest.mark.django_db
class TestReopen:
    # BT2.63
    def test_reopen_happy_path(self, tech, ready_study):
        user, client = tech
        client.post(url("complete", ready_study.pk), {}, format="json")

        data = assertSuccess(
            client.post(url("reopen", ready_study.pk), {}, format="json")
        )

        ready_study.refresh_from_db()
        assert (
            orderOf(ready_study).status == "images_uploading"
            and orderOf(ready_study).version == 3
        )
        assert ready_study.completed_at is None and ready_study.completed_by is None
        assert data["completed"] is False
        assertAudited(
            audit_actions.STUDY_REOPEN,
            actor=user,
            target=ready_study,
            changes={"order_status": ["ready_for_read", "images_uploading"]},
        )

    # BT2.64
    def test_reopen_when_not_complete_is_a_noop(self, tech, ready_study):
        _, client = tech

        assertSuccess(client.post(url("reopen", ready_study.pk), {}, format="json"))

        assert (
            orderOf(ready_study).status == "scheduled"
            and orderOf(ready_study).version == 1
        )
        assertNotAudited(audit_actions.STUDY_REOPEN)

    # BT2.65
    def test_reopen_rejects_stale_version_locked_and_cancelled(self, tech, ready_study):
        _, client = tech
        client.post(url("complete", ready_study.pk), {}, format="json")

        assertError(
            client.post(url("reopen", ready_study.pk), {"version": 1}, format="json"),
            409,
            "edit_conflict",
        )
        assert orderOf(ready_study).status == "ready_for_read"

        type(ready_study).objects.filter(pk=ready_study.pk).update(
            locked_at=timezone.now()
        )
        assertError(
            client.post(url("reopen", ready_study.pk), {}, format="json"),
            409,
            "series_locked",
        )

        type(ready_study).objects.filter(pk=ready_study.pk).update(locked_at=None)
        Order.objects.filter(pk=ready_study.order_id).update(status="cancelled")
        assertError(
            client.post(url("reopen", ready_study.pk), {}, format="json"),
            409,
            "order_cancelled",
        )

    # BT2.66
    def test_reopen_mass_assignment_and_validation(self, tech, ready_study):
        _, client = tech
        client.post(url("complete", ready_study.pk), {}, format="json")

        assertValidationError(
            client.post(url("reopen", ready_study.pk), {"version": 0}, format="json"),
            "version",
        )
        assertSuccess(
            client.post(
                url("reopen", ready_study.pk),
                {"status": "reported", "locked_at": "2000-01-01"},
                format="json",
            )
        )

        assert orderOf(ready_study).status == "images_uploading"
        ready_study.refresh_from_db()
        assert ready_study.locked_at is None

    # BT2.67
    def test_reopen_unknown_study_404(self, tech):
        _, client = tech

        assertError(
            client.post(url("reopen", uuid.uuid4()), {}, format="json"),
            404,
            "not_found",
        )


def addPrior(user, patient, day, ready=True, **order):
    prior = makeStudy(patient, user, day=day, **order)
    if ready:
        makeInstance(getSeries(prior), user)
    return prior


@pytest.mark.django_db
class TestPriorStudies:
    # BT2.68
    def test_newest_first_with_suggestion_and_audit(self, radiologist, patient):
        user, client = radiologist
        current = makeStudy(patient, user, day=date(2026, 3, 1))
        old = addPrior(user, patient, date(2026, 1, 1))
        new = addPrior(user, patient, date(2026, 2, 1))
        other_patient = makePatient(user)
        addPrior(user, other_patient, date(2026, 2, 10))  # other patient
        addPrior(user, patient, date(2026, 2, 11), ready=False)  # no images
        addPrior(
            user, patient, date(2026, 2, 12), status=OrderStatusEnum.CANCELLED.value
        )
        addPrior(user, patient, date(2026, 4, 1))  # later than current

        rows = assertPaginated(client.get(url("prior-studies", current.pk)))

        assert [r["id"] for r in rows] == [str(new.pk), str(old.pk)]
        assert [r["is_suggested"] for r in rows] == [True, False]
        assert set(rows[0]) == {
            "id",
            "exam_date",
            "accession_number",
            "ready_count",
            "is_suggested",
        }
        assert rows[0]["exam_date"] == "2026-02-01" and rows[0]["ready_count"] == 1
        row = assertAudited(
            audit_actions.STUDY_PRIORS_VIEW,
            actor=user,
            target=current,
            changes={"results": 2},
        )
        assert row.category == "read"

    # BT2.69
    def test_no_priors_is_empty_and_still_audited(self, radiologist, patient):
        user, client = radiologist
        current = makeStudy(patient, user)

        rows = assertPaginated(client.get(url("prior-studies", current.pk)))

        assert rows == []
        assertAudited(audit_actions.STUDY_PRIORS_VIEW, changes={"results": 0})

    # BT2.70
    def test_suggestion_only_on_first_page(self, radiologist, patient):
        user, client = radiologist
        current = makeStudy(patient, user, day=date(2026, 6, 1))
        for month in (1, 2, 3):
            addPrior(user, patient, date(2026, month, 1))

        page1 = assertPaginated(
            client.get(url("prior-studies", current.pk), {"page_size": 2})
        )
        page2 = assertPaginated(
            client.get(url("prior-studies", current.pk), {"page_size": 2, "page": 2})
        )

        assert [r["is_suggested"] for r in page1] == [True, False]
        assert [r["is_suggested"] for r in page2] == [False]

    # BT2.71
    def test_prior_with_same_timestamp_is_not_listed(self, radiologist, patient):
        user, client = radiologist
        current = makeStudy(patient, user, day=date(2026, 3, 1))
        addPrior(user, patient, date(2026, 3, 1))  # same instant: not "earlier"

        assert assertPaginated(client.get(url("prior-studies", current.pk))) == []

    # BT2.72
    def test_technologist_is_403_and_no_audit(self, tech, patient):
        user, client = tech
        current = makeStudy(patient, user)

        assert client.get(url("prior-studies", current.pk)).status_code == 403

        assertNotAudited(audit_actions.STUDY_PRIORS_VIEW)

    # BT2.73
    def test_unknown_study_404_and_page_size_cap(self, radiologist, patient):
        user, client = radiologist

        assertError(client.get(url("prior-studies", uuid.uuid4())), 404, "not_found")
        current = makeStudy(patient, user)
        resp = client.get(url("prior-studies", current.pk), {"page_size": 999999})
        assert resp.status_code == 200

    # BT2.74
    def test_audit_row_holds_no_accession_or_name(self, radiologist, patient):
        user, client = radiologist
        current = makeStudy(patient, user, day=date(2026, 3, 1))
        prior = addPrior(user, patient, date(2026, 1, 1))

        client.get(url("prior-studies", current.pk))

        for row in AuditLog.objects.all():
            blob = f"{row.target_repr} {row.changes}"
            assert prior.order.accession_number not in blob
            assert patient.mrn not in blob and patient.last_name not in blob


def put(client, study, new_id):
    return client.put(
        url("comparison", study.pk), {"comparison_study_id": new_id}, format="json"
    )


@pytest.fixture
def pair(radiologist, patient):
    """(current, prior) of one patient; prior is earlier and has a ready image."""
    user = radiologist[0]
    prior = addPrior(user, patient, date(2026, 1, 1))
    current = makeStudy(patient, user, day=date(2026, 2, 1))
    return current, prior


@pytest.mark.django_db
class TestComparison:
    # BT2.75
    def test_link_change_and_clear(self, radiologist, patient, pair):
        user, client = radiologist
        current, prior = pair
        newer = addPrior(user, patient, date(2026, 1, 15))

        data = assertSuccess(put(client, current, str(prior.pk)))
        assert data["comparison_study"]["id"] == str(prior.pk)
        assertSuccess(put(client, current, str(newer.pk)))
        assertSuccess(put(client, current, None))

        current.refresh_from_db()
        assert current.comparison_study_id is None
        changes = [
            r.changes
            for r in AuditLog.objects.filter(
                action=audit_actions.STUDY_COMPARISON_SET
            ).order_by("created_at")
        ]
        assert changes == [
            {"comparison_study_id": [None, str(prior.pk)]},
            {"comparison_study_id": [str(prior.pk), str(newer.pk)]},
            {"comparison_study_id": [str(newer.pk), None]},
        ]

    # BT2.76
    def test_same_value_is_a_noop_without_audit(self, radiologist, pair):
        current, prior = pair

        put(radiologist[1], current, str(prior.pk))
        put(radiologist[1], current, str(prior.pk))
        put(radiologist[1], current, None)
        put(radiologist[1], current, None)

        assert (
            AuditLog.objects.filter(action=audit_actions.STUDY_COMPARISON_SET).count()
            == 2
        )

    # BT2.77
    def test_self_link_is_not_a_prior(self, radiologist, pair):
        current, _ = pair

        assertError(
            put(radiologist[1], current, str(current.pk)), 422, "comparison_not_prior"
        )

        current.refresh_from_db()
        assert current.comparison_study_id is None

    # BT2.78
    def test_other_patient_is_a_mismatch(self, radiologist, pair):
        current, _ = pair
        stranger = addPrior(
            radiologist[0], makePatient(radiologist[0]), date(2026, 1, 2)
        )

        assertError(
            put(radiologist[1], current, str(stranger.pk)),
            422,
            "comparison_patient_mismatch",
        )

    # BT2.79
    def test_later_study_is_not_a_prior(self, radiologist, patient, pair):
        current, _ = pair
        later = addPrior(radiologist[0], patient, date(2026, 5, 1))

        assertError(
            put(radiologist[1], current, str(later.pk)), 422, "comparison_not_prior"
        )

    # BT2.80
    def test_prior_without_images_or_cancelled_is_not_a_prior(
        self, radiologist, patient, pair
    ):
        current, _ = pair
        empty = addPrior(radiologist[0], patient, date(2026, 1, 3), ready=False)
        cancelled = addPrior(
            radiologist[0], patient, date(2026, 1, 4), status="cancelled"
        )

        assertError(
            put(radiologist[1], current, str(empty.pk)), 422, "comparison_not_prior"
        )
        assertError(
            put(radiologist[1], current, str(cancelled.pk)), 422, "comparison_not_prior"
        )

    # BT2.81
    def test_failed_change_keeps_the_old_link(self, radiologist, pair):
        current, prior = pair
        put(radiologist[1], current, str(prior.pk))

        put(radiologist[1], current, str(current.pk))

        current.refresh_from_db()
        assert current.comparison_study_id == prior.pk
        assert (
            AuditLog.objects.filter(action=audit_actions.STUDY_COMPARISON_SET).count()
            == 1
        )

    # BT2.82
    def test_unknown_comparison_study_is_404(self, radiologist, pair):
        current, _ = pair

        assertError(put(radiologist[1], current, str(uuid.uuid4())), 404, "not_found")

    # BT2.83
    def test_locked_study_is_409_even_to_clear(self, radiologist, pair):
        current, prior = pair
        put(radiologist[1], current, str(prior.pk))
        type(current).objects.filter(pk=current.pk).update(locked_at=timezone.now())

        assertError(put(radiologist[1], current, None), 409, "series_locked")
        assertError(put(radiologist[1], current, str(prior.pk)), 409, "series_locked")

        current.refresh_from_db()
        assert current.comparison_study_id == prior.pk

    # BT2.84
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"comparison_study_id": "not-a-uuid"},
            {"comparison_study_id": 5},
            {"comparison_study_id": ""},
            {"comparison_study_id": [1]},
        ],
        ids=["missing", "not_uuid", "number", "empty_string", "list"],
    )
    def test_invalid_body_is_422(self, radiologist, pair, body):
        current, _ = pair

        resp = radiologist[1].put(url("comparison", current.pk), body, format="json")

        assertValidationError(resp, "comparison_study_id")

    # BT2.85
    def test_mass_assignment_is_ignored(self, radiologist, pair):
        current, prior = pair
        body = {
            "comparison_study_id": str(prior.pk),
            "locked_at": "2000-01-01T00:00:00Z",
            "completed_at": "2000-01-01T00:00:00Z",
            "order_id": str(uuid.uuid4()),
        }

        assertSuccess(
            radiologist[1].put(url("comparison", current.pk), body, format="json")
        )

        current.refresh_from_db()
        assert current.comparison_study_id == prior.pk
        assert current.locked_at is None and current.completed_at is None

    # BT2.86
    def test_technologist_cannot_link_and_unknown_study_404(
        self, tech, radiologist, pair
    ):
        current, prior = pair

        assert put(tech[1], current, str(prior.pk)).status_code == 403
        assertError(
            put(radiologist[1], type(current)(pk=uuid.uuid4()), None), 404, "not_found"
        )

        current.refresh_from_db()
        assert current.comparison_study_id is None

    # BT2.87
    def test_comparison_audit_holds_ids_only(self, radiologist, pair):
        current, prior = pair

        put(radiologist[1], current, str(prior.pk))

        row = AuditLog.objects.get(action=audit_actions.STUDY_COMPARISON_SET)
        blob = f"{row.target_repr} {row.changes}"
        assert (
            prior.order.accession_number not in blob
            and current.order.accession_number not in blob
        )
