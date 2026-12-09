"""PATCH admin/series/<id>: tag a series as an expected series, and the Complete rule
that depends on the tags. Synthetic data only."""

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertNotAudited
from app_imaging.enums import PROCEDURE_SERIES
from app_imaging.models import Series, Study
from app_imaging.test_utils import makeInstance, makeSeries, makeStudy
from app_ris.models import Order
from utils_common.test_utils import assertError, assertSuccess, assertValidationError

STROKE_LABELS = [label for _, label in PROCEDURE_SERIES["mri_brain_stroke"]]


def tagUrl(pk):
    return reverse("app_imaging:v1:admin-series-detail", kwargs={"pk": pk})


def completeUrl(study_id):
    return reverse("app_imaging:v1:admin-study-complete", kwargs={"pk": study_id})


def patchTag(client, series_id, slot):
    return client.patch(tagUrl(series_id), {"slot": slot}, format="json")


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0], tagged=False)  # nothing uploaded yet


@pytest.fixture
def series(study):
    return makeSeries(study, description="AX DWI")


@pytest.mark.django_db
class TestTagSeries:
    # BT2.200
    def test_tag_sets_the_slot_and_returns_the_overview(self, tech, study, series):
        user, client = tech

        data = assertSuccess(patchTag(client, series.pk, "stroke"))

        series.refresh_from_db()
        assert series.slot == "stroke"
        row = next(item for item in data["series"] if item["id"] == str(series.pk))
        assert row["slot"] == "stroke" and row["slot_label"] == STROKE_LABELS[0]
        expected = next(e for e in data["expected_series"] if e["slot"] == "stroke")
        assert expected["series_id"] == str(series.pk)
        assert data["id"] == str(study.pk)

    # BT2.201
    def test_tag_is_audited_with_old_and_new_slot_only(self, tech, series):
        user, client = tech

        patchTag(client, series.pk, "edema")
        patchTag(client, series.pk, "vessels")

        rows = AuditLog.objects.filter(action=audit_actions.SERIES_TAG).order_by(
            "created_at"
        )
        assert [row.changes for row in rows] == [
            {"slot": [None, "edema"]},
            {"slot": ["edema", "vessels"]},
        ]
        assert rows[0].actor == user and rows[0].category == "write"
        assert rows[0].target_id == str(series.pk)
        assert "AX DWI" not in f"{rows[0].target_repr} {rows[0].changes}"

    # BT2.202
    def test_null_removes_the_tag(self, tech, series):
        _, client = tech
        patchTag(client, series.pk, "stroke")

        data = assertSuccess(patchTag(client, series.pk, None))

        series.refresh_from_db()
        assert series.slot is None
        assert all(e["series_id"] is None for e in data["expected_series"])
        assert AuditLog.objects.filter(action=audit_actions.SERIES_TAG).latest(
            "created_at"
        ).changes == {"slot": ["stroke", None]}

    # BT2.203
    def test_same_slot_again_is_a_noop_without_audit(self, tech, series):
        _, client = tech
        patchTag(client, series.pk, "stroke")

        assertSuccess(patchTag(client, series.pk, "stroke"))

        assert AuditLog.objects.filter(action=audit_actions.SERIES_TAG).count() == 1

    # BT2.204
    def test_untagging_an_untagged_series_is_a_noop(self, tech, series):
        _, client = tech

        assertSuccess(patchTag(client, series.pk, None))

        assertNotAudited(audit_actions.SERIES_TAG)

    # BT2.205
    def test_slot_of_another_procedure_is_422(self, tech, patient, series):
        _, client = tech
        errors = assertValidationError(patchTag(client, series.pk, "ax_brain"), "slot")

        assert errors["slot"]  # a real slot, but not of the stroke protocol
        series.refresh_from_db()
        assert series.slot is None
        assertNotAudited(audit_actions.SERIES_TAG)

    # BT2.206
    @pytest.mark.parametrize(
        "slot",
        [
            "nope",
            "",
            " stroke",
            "STROKE",
            "stroke\x00",
            "' OR '1'='1",
            5,
            True,
            ["stroke"],
        ],
    )
    def test_unknown_or_malformed_slot_is_422(self, tech, series, slot):
        _, client = tech

        assertValidationError(patchTag(client, series.pk, slot), "slot")

        series.refresh_from_db()
        assert series.slot is None

    # BT2.207
    def test_missing_slot_key_is_422(self, tech, series):
        _, client = tech

        resp = client.patch(tagUrl(series.pk), {}, format="json")

        assertValidationError(resp, "slot")

    # BT2.208
    def test_slot_already_on_another_series_is_409_slot_taken(
        self, tech, study, series
    ):
        _, client = tech
        other = makeSeries(study, description="AX DWI 2")
        patchTag(client, other.pk, "stroke")

        resp = patchTag(client, series.pk, "stroke")

        assertError(resp, 409, "slot_taken")
        series.refresh_from_db()
        other.refresh_from_db()
        assert series.slot is None and other.slot == "stroke"
        assert AuditLog.objects.filter(action=audit_actions.SERIES_TAG).count() == 1

    # BT2.209
    def test_the_same_slot_in_another_study_is_fine(self, tech, patient, series):
        user, client = tech
        other_study = makeStudy(patient, user, tagged=False)
        other = makeSeries(other_study)
        patchTag(client, series.pk, "stroke")

        assertSuccess(patchTag(client, other.pk, "stroke"))

    # BT2.210
    def test_moving_a_tag_needs_untag_first(self, tech, study, series):
        _, client = tech
        other = makeSeries(study)
        patchTag(client, series.pk, "stroke")

        assertError(patchTag(client, other.pk, "stroke"), 409, "slot_taken")
        assertSuccess(patchTag(client, series.pk, None))
        assertSuccess(patchTag(client, other.pk, "stroke"))

    # BT2.211
    def test_cancelled_order_is_409(self, tech, study, series):
        _, client = tech
        Order.objects.filter(pk=study.order_id).update(status="cancelled")

        assertError(patchTag(client, series.pk, "stroke"), 409, "order_cancelled")

        series.refresh_from_db()
        assert series.slot is None
        assertNotAudited(audit_actions.SERIES_TAG)

    # BT2.212
    def test_locked_study_is_409_even_to_untag(self, tech, study, series):
        _, client = tech
        patchTag(client, series.pk, "stroke")
        Study.objects.filter(pk=study.pk).update(locked_at=timezone.now())

        assertError(patchTag(client, series.pk, None), 409, "series_locked")

        series.refresh_from_db()
        assert series.slot == "stroke"

    # BT2.213
    def test_unknown_and_malformed_series_ids_are_404(self, tech):
        _, client = tech

        for pk in (uuid.uuid4(),):
            assertError(patchTag(client, pk, "stroke"), 404, "not_found")
        for raw in ("abc", "0", "-1", "../" + "a" * 8, "1;DROP"):
            resp = client.patch(
                "/imaging/v1/admin/series/" + raw, {"slot": None}, format="json"
            )
            assert resp.status_code == 404, raw

    # BT2.214
    def test_mass_assignment_is_ignored(self, tech, study, series):
        _, client = tech
        other_study = makeStudy(series.study.order.patient, tech[0], tagged=False)

        resp = client.patch(
            tagUrl(series.pk),
            {
                "slot": "stroke",
                "study": str(other_study.pk),
                "study_id": str(other_study.pk),
                "series_instance_uid": "1.2.3",
                "description": "ZZHACK",
                "modality": "CT",
                "display_order": 99,
            },
            format="json",
        )

        assertSuccess(resp)
        series.refresh_from_db()
        assert series.study_id == study.pk and series.slot == "stroke"
        assert series.description == "AX DWI" and series.series_instance_uid != "1.2.3"
        assert series.modality == "MR" and series.display_order != 99

    # BT2.215
    def test_matrix_roles(self, tech, radiologist, desk, admin_staff, study, series):
        for role, (_, client), expected in (
            ("tech", tech, 200),
            ("desk", desk, 200),  # 2026-12-04: Front desk fixes the case too
            ("radiologist", radiologist, 403),
            ("admin", admin_staff, 403),
        ):
            resp = patchTag(client, series.pk, None)
            assert resp.status_code == expected, role

    # BT2.216
    def test_anonymous_and_bad_token_are_401(self, api_client, series):
        url = tagUrl(series.pk)

        assert api_client.patch(url, {"slot": None}, format="json").status_code == 401
        api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
        assert api_client.patch(url, {"slot": None}, format="json").status_code == 401

    # BT2.217
    def test_wrong_methods_are_405(self, tech, series):
        _, client = tech

        for method in ("get", "put", "post", "delete"):
            resp = getattr(client, method)(tagUrl(series.pk))
            assert resp.status_code == 405, method

    # BT2.218
    def test_forbidden_caller_changes_nothing_and_is_not_audited(
        self, radiologist, series
    ):
        _, client = radiologist

        assert patchTag(client, series.pk, "stroke").status_code == 403

        series.refresh_from_db()
        assert series.slot is None
        assertNotAudited(audit_actions.SERIES_TAG)

    # BT2.219
    def test_slot_unique_constraint_holds_in_the_db(self, study, series):
        other = makeSeries(study)
        Series.objects.filter(pk=series.pk).update(slot="stroke")

        from django.db import IntegrityError, transaction

        with pytest.raises(IntegrityError), transaction.atomic():
            Series.objects.filter(pk=other.pk).update(slot="stroke")

    # BT2.220
    def test_query_count_is_bounded(self, tech, study, series):
        _, client = tech
        for _ in range(8):
            makeSeries(study)

        with CaptureQueriesContext(connection) as few:
            patchTag(client, series.pk, "stroke")
        for _ in range(8):
            makeSeries(study)
        patchTag(client, series.pk, None)
        with CaptureQueriesContext(connection) as many:
            patchTag(client, series.pk, "stroke")

        assert len(many) <= len(few) + 2  # does not grow with the series count


@pytest.mark.django_db
class TestCompleteNeedsTags:
    def tagAll(self, study, user):
        """One ready image per expected slot, each on its own tagged series."""
        for position, (slot, label) in enumerate(
            PROCEDURE_SERIES[study.order.procedure], start=1
        ):
            makeInstance(
                makeSeries(study, slot=slot, description=label, display_order=position),
                user,
            )

    # BT2.221
    def test_untagged_uploads_cannot_complete_and_list_every_missing_label(
        self, tech, study, series
    ):
        user, client = tech
        makeInstance(series, user)  # ready, but untagged

        resp = client.post(completeUrl(study.pk), {}, format="json")

        assert resp.status_code == 409
        body = resp.json()
        assert body["code"] == "expected_series_missing"
        assert body["details"]["missing"] == STROKE_LABELS  # in display order
        assert Order.objects.get(pk=study.order_id).status == "scheduled"
        assertNotAudited(audit_actions.STUDY_COMPLETE)

    # BT2.222
    def test_tagged_series_without_a_ready_image_is_still_missing(self, tech, study):
        user, client = tech
        self.tagAll(study, user)
        gone = study.series.get(slot="edema")
        gone.instances.all().update(status="processing")

        resp = client.post(completeUrl(study.pk), {}, format="json")

        assert resp.status_code == 409
        assert resp.json()["details"]["missing"] == ["AX T2 Flair"]

    # BT2.223
    def test_a_rejected_only_series_does_not_count(self, tech, study):
        user, client = tech
        self.tagAll(study, user)
        study.series.get(slot="vessels").instances.all().update(
            status="rejected", reject_reason="invalid_dicom"
        )

        resp = client.post(completeUrl(study.pk), {}, format="json")

        assert resp.status_code == 409
        assert resp.json()["details"]["missing"] == ["AX T2"]

    # BT2.224
    def test_a_deleted_only_series_does_not_count(self, tech, study):
        user, client = tech
        self.tagAll(study, user)
        study.series.get(slot="stroke").instances.all().update(
            deleted_at=timezone.now()
        )

        resp = client.post(completeUrl(study.pk), {}, format="json")

        assert resp.status_code in (409, 422)  # the first slot has no image left

    # BT2.225
    def test_all_tagged_and_ready_completes_with_any_number_of_extra_series(
        self, tech, study
    ):
        user, client = tech
        self.tagAll(study, user)
        for number in range(3):  # extra untagged series are allowed
            makeInstance(makeSeries(study, description=f"EXTRA {number}"), user)

        data = assertSuccess(client.post(completeUrl(study.pk), {}, format="json"))

        assert data["order_status"] == "ready_for_read" and data["completed"] is True
        assert len(data["series"]) == 9
        assert all(e["series_id"] for e in data["expected_series"])

    # BT2.226
    def test_untagging_after_complete_attempt_blocks_again(self, tech, study):
        user, client = tech
        self.tagAll(study, user)
        edema = study.series.get(slot="edema")
        patchTag(client, edema.pk, None)

        resp = client.post(completeUrl(study.pk), {}, format="json")

        assert resp.status_code == 409
        assert resp.json()["details"]["missing"] == ["AX T2 Flair"]

    # BT2.227
    def test_another_procedure_needs_its_own_slots(self, tech, patient):
        user, client = tech
        ct = makeStudy(patient, user, tagged=False, procedure="xray_chest")
        series = makeSeries(ct)
        makeInstance(series, user)
        patchTag(client, series.pk, "pa")

        resp = client.post(completeUrl(ct.pk), {}, format="json")

        assert resp.status_code == 409
        assert resp.json()["details"]["missing"] == ["Lateral view"]


@pytest.mark.django_db
def test_overview_never_carries_the_birth_date_anywhere(tech, patient, series):
    import json

    user, client = tech
    patient.birth_date = "1931-07-09"
    patient.save()

    body = patchTag(client, series.pk, "stroke").json()
    text = json.dumps(body).lower()

    assert "birth" not in text and "dob" not in text
    for needle in ("1931-07-09", "19310709", "07/09/1931"):
        assert needle not in text
    assert body["data"]["patient"]["age_band"].startswith("Age ")
    assert body["data"]["patient"]["sex"] == patient.sex
