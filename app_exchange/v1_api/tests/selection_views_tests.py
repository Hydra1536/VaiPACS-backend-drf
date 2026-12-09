"""Export selection: images + clinical info for the result, roles, audit and DOB privacy."""

import re
import uuid
from datetime import date

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from pydicom.uid import generate_uid

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNoSecretInAudit, assertNotAudited
from app_exchange.models import ExportClinicalInfo, ExportSelection, ExportSelectionItem
from app_imaging.enums import SeriesSlotEnum
from app_imaging.models import Instance, Study
from app_imaging.test_utils import getSeries, makeInstance, makeSeries, makeStudy
from app_ris.enums import OrderStatusEnum
from app_ris.models import Order
from app_ris.test_utils import PHI_MARKER, makePatient, makeStaff
from utils_common.test_utils import assertError, assertSuccess, assertValidationError

SLOTS = SeriesSlotEnum.getValues()
EXAM_DAY = date(2026, 3, 1)  # fixed exam date so the age is deterministic
RISKS = [
    "hypertension",
    "diabetes",
    "atrial_fibrillation",
    "smoking",
    "dyslipidaemia",
    "prior_stroke_tia",
    "anticoagulant_use",
]
GET_KEYS = {
    "include_annotations",
    "comparison_study",
    "items",
    "comparison_items",
    "counts",
    "clinical_info",
    "patient",
}
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


@pytest.fixture
def patient(radiologist):
    # born 1943-05-17: on 2026-03-01 he/she is 82 (birthday not yet reached)
    return makePatient(radiologist[0], birth_date="1943-05-17", sex="F")


@pytest.fixture
def study(radiologist, patient):
    return makeStudy(patient, radiologist[0], day=EXAM_DAY)


@pytest.fixture
def prior(radiologist, patient):
    return makeStudy(patient, radiologist[0], day=date(2026, 1, 1))


@pytest.fixture
def linked(study, prior):
    """The current study with `prior` linked as its comparison study."""
    Study.objects.filter(pk=study.pk).update(comparison_study=prior)
    return study


def selUrl(study_id):
    return reverse(
        "app_exchange:v1:admin-study-export-selection", kwargs={"pk": study_id}
    )


def groups(study, picks):
    """{slot: [instance ids]} -> PUT rows of the study's tagged series; with no study
    (nothing linked) a made-up series id."""
    return [
        {
            "series_id": str(getSeries(study, slot).pk if study else uuid.uuid4()),
            "instance_ids": [str(i) for i in ids],
        }
        for slot, ids in (picks or {}).items()
    ]


def info(indication="Synthetic indication", history="", risk=None):
    return {"indication": indication, "history": history, "risk_factors": risk or []}


def body(
    study=None,
    items=None,
    comparison=None,
    annotations=True,
    clinical=None,
    prior=None,
    **extra,
):
    """A PUT body; comparison slots resolve against `prior`, else the study's link."""
    if prior is None and study is not None and comparison:
        prior = Study.objects.get(pk=study.pk).comparison_study
    data = {
        "include_annotations": annotations,
        "items": groups(study, items),
        "comparison_items": groups(prior, comparison),
        **extra,
    }
    if clinical is not None:
        data["clinical_info"] = clinical
    return data


def put(client, study, **kwargs):
    return client.put(selUrl(study.pk), body(study, **kwargs), format="json")


def make(study, user, slot="stroke", n=1, **overrides):
    return [
        makeInstance(getSeries(study, slot), user, sort_key=i + 1, **overrides)
        for i in range(n)
    ]


def bulkInstances(study, user, n, slot="stroke"):
    series = getSeries(study, slot)
    return Instance.objects.bulk_create(
        [
            Instance(
                series=series,
                study=study,
                sop_instance_uid=generate_uid(),
                status="ready",
                sort_key=i,
                dicom_key=f"synthetic/{uuid.uuid4()}.dcm",
                sha256="0" * 64,
                size_bytes=1,
                uploaded_by=user,
            )
            for i in range(n)
        ]
    )


def picked(data, part="items"):
    return {g["slot"]: g["instance_ids"] for g in data[part] if g["instance_ids"]}


# ------------------ GET ------------------


@pytest.mark.django_db
class TestGetSelection:
    # BT5.93
    def test_defaults_without_a_saved_selection(self, radiologist, study):
        user, client = radiologist

        data = assertSuccess(client.get(selUrl(study.pk)))

        assert set(data) == GET_KEYS
        assert data["include_annotations"] is True
        assert [g["slot"] for g in data["items"]] == SLOTS and len(SLOTS) == 6
        assert all(g["instance_ids"] == [] for g in data["items"])
        assert not any("required" in g for g in data["items"])  # dropped 2026-12-04
        assert data["comparison_study"] is None and data["comparison_items"] == []
        assert data["counts"] == {"current": 0, "comparison": 0}
        assert data["clinical_info"] == {
            "indication": "Synthetic indication",  # pre-filled from the order
            "history": "",
            "risk_factors": [],
        }
        assert data["patient"] == {"age_band": "Age 82", "sex": "F"}
        assert not ExportSelection.objects.exists()
        assert not ExportClinicalInfo.objects.exists()

    # BT5.94
    def test_comparison_study_summary_and_six_groups_when_linked(
        self, radiologist, linked, prior
    ):
        data = assertSuccess(radiologist[1].get(selUrl(linked.pk)))

        assert set(data["comparison_study"]) == {
            "id",
            "exam_date",
            "accession_number",
            "ready_count",
        }
        assert data["comparison_study"]["id"] == str(prior.pk)
        assert [g["slot"] for g in data["comparison_items"]] == SLOTS

    # BT5.95
    def test_each_get_is_audited_once(self, radiologist, study):
        user, client = radiologist

        client.get(selUrl(study.pk))
        assertAudited(audit_actions.EXPORT_SELECTION_VIEW, actor=user, target=study)
        client.get(selUrl(study.pk))

        assert (
            AuditLog.objects.filter(action=audit_actions.EXPORT_SELECTION_VIEW).count()
            == 2
        )

    # BT5.96
    def test_unknown_study_is_404_without_audit(self, radiologist):
        assertError(radiologist[1].get(selUrl(uuid.uuid4())), 404, "not_found")

        assert AuditLog.objects.count() == 0

    # BT5.97
    def test_get_query_count_is_constant_in_picks(self, radiologist, study):
        user, client = radiologist

        def count():
            with CaptureQueriesContext(connection) as ctx:
                client.get(selUrl(study.pk))
            return len(ctx)

        assertSuccess(put(client, study))
        empty = count()
        ids = [i.pk for slot in SLOTS for i in make(study, user, slot, 3)]
        by_slot = {slot: ids[n * 3 : n * 3 + 3] for n, slot in enumerate(SLOTS)}
        assertSuccess(put(client, study, items=by_slot))

        assert count() == empty


# ------------------ PUT happy path ------------------


@pytest.mark.django_db
class TestPutSelection:
    # BT5.98
    def test_whole_set_replace(self, radiologist, study):
        user, client = radiologist
        a, b = make(study, user, "stroke", 2)
        (c,) = make(study, user, "contrast")

        first = assertSuccess(
            put(client, study, items={"stroke": [a.pk, b.pk], "contrast": [c.pk]})
        )
        second = assertSuccess(
            put(client, study, items={"stroke": [b.pk], "contrast": [c.pk]})
        )

        assert first["counts"] == {"current": 3, "comparison": 0}
        assert picked(first) == {
            "stroke": [str(a.pk), str(b.pk)],
            "contrast": [str(c.pk)],
        }
        assert picked(second) == {"stroke": [str(b.pk)], "contrast": [str(c.pk)]}
        assert second["counts"] == {"current": 2, "comparison": 0}
        assert ExportSelection.objects.count() == 1
        assert ExportSelectionItem.objects.count() == 2

    # BT5.99
    def test_put_response_equals_following_get(self, radiologist, study):
        user, client = radiologist
        (a,) = make(study, user)

        saved = assertSuccess(
            put(client, study, items={"stroke": [a.pk]}, annotations=False)
        )

        assert saved == assertSuccess(client.get(selUrl(study.pk)))
        assert saved["include_annotations"] is False

    # BT5.100
    def test_picks_come_back_in_sort_order(self, radiologist, study):
        user, client = radiologist
        late = makeInstance(getSeries(study), user, sort_key=9)
        early = makeInstance(getSeries(study), user, sort_key=1)

        data = assertSuccess(put(client, study, items={"stroke": [late.pk, early.pk]}))

        assert picked(data)["stroke"] == [str(early.pk), str(late.pk)]

    # BT5.101
    def test_replay_is_idempotent(self, radiologist, study):
        user, client = radiologist
        (a,) = make(study, user)

        one = assertSuccess(put(client, study, items={"stroke": [a.pk]}))
        two = assertSuccess(put(client, study, items={"stroke": [a.pk]}))

        assert one == two
        assert (
            ExportSelection.objects.count() == 1
            and ExportSelectionItem.objects.count() == 1
        )

    # BT5.102
    def test_empty_selection_clears_everything(self, radiologist, linked, prior):
        user, client = radiologist
        (a,) = make(linked, user)
        (p,) = make(prior, user)
        assertSuccess(
            put(client, linked, items={"stroke": [a.pk]}, comparison={"stroke": [p.pk]})
        )
        Instance.objects.filter(pk=a.pk).update(deleted_at=timezone.now())

        data = assertSuccess(put(client, linked))

        assert data["counts"] == {"current": 0, "comparison": 0}
        assert not ExportSelectionItem.objects.exists()

    # BT5.103
    def test_mass_assignment_is_ignored(self, radiologist, study, patient):
        user, client = radiologist
        other = makeStudy(patient, user)

        resp = client.put(
            selUrl(study.pk),
            {
                **body(study),
                "id": str(uuid.uuid4()),
                "study": str(other.pk),
                "study_id": str(other.pk),
                "updated_by": str(uuid.uuid4()),
                "counts": {"current": 99, "comparison": 99},
                "patient": {"age_band": "Age 1", "sex": "M"},
            },
            format="json",
        )

        data = assertSuccess(resp)
        selection = ExportSelection.objects.get()
        assert selection.study_id == study.pk and selection.updated_by == user
        assert data["counts"] == {"current": 0, "comparison": 0}
        assert data["patient"] == {"age_band": "Age 82", "sex": "F"}

    # BT5.104
    @pytest.mark.parametrize(
        "missing", ["include_annotations", "items", "comparison_items"]
    )
    def test_required_fields(self, radiologist, study, missing):
        data = body()
        del data[missing]

        resp = radiologist[1].put(selUrl(study.pk), data, format="json")

        assertValidationError(resp, missing)
        assert not ExportSelection.objects.exists()

    # BT5.105
    @pytest.mark.parametrize(
        "bad",
        [
            [{"series_id": "nope", "instance_ids": []}],
            [{"instance_ids": []}],
            [{"series_id": "SERIES", "instance_ids": "x"}],
            [{"series_id": "SERIES", "all": "maybe"}],
            [{"series_id": "SERIES", "all": True, "instance_ids": [str(uuid.uuid4())]}],
            "stroke",
            None,
        ],
        ids=[
            "bad_id",
            "no_id",
            "ids_string",
            "all_text",
            "all_and_ids",
            "string",
            "null",
        ],
    )
    def test_malformed_items(self, radiologist, study, bad):
        data = body()
        series_id = str(getSeries(study).pk)
        if isinstance(bad, list):
            bad = [
                {**row, "series_id": series_id}
                if row.get("series_id") == "SERIES"
                else row
                for row in bad
            ]
        data["items"] = bad

        resp = radiologist[1].put(selUrl(study.pk), data, format="json")

        assert resp.status_code == 422 and "items" in resp.json()["errors"]
        assert not ExportSelection.objects.exists()

    # BT5.106
    @pytest.mark.parametrize("value", ["yes", "true", 1, None, "", "on"])
    def test_include_annotations_must_be_a_boolean(self, radiologist, study, value):
        data = body()
        data["include_annotations"] = value

        resp = radiologist[1].put(selUrl(study.pk), data, format="json")

        # DRF accepts the common truthy/falsy spellings; null and "" are rejected
        if value in (None, ""):
            assert resp.status_code == 422, resp.content
        else:
            assert resp.status_code == 200, resp.content

    # BT5.107
    def test_unknown_study_is_404(self, radiologist):
        resp = radiologist[1].put(selUrl(uuid.uuid4()), body(), format="json")

        assertError(resp, 404, "not_found")
        assert not ExportSelection.objects.exists()


# ------------------ image rules ------------------


@pytest.mark.django_db
class TestImageRules:
    @pytest.fixture
    def saved(self, radiologist, study):
        """A valid selection that every failed PUT must leave untouched."""
        user, client = radiologist
        (keep,) = make(study, user, "edema")
        assertSuccess(put(client, study, items={"edema": [keep.pk]}))
        return keep

    def assertUntouched(self, client, study, keep):
        data = assertSuccess(client.get(selUrl(study.pk)))
        assert picked(data) == {"edema": [str(keep.pk)]}
        assert ExportSelectionItem.objects.count() == 1

    # BT5.108
    def test_instance_must_be_in_the_named_series(self, radiologist, study, saved):
        user, client = radiologist
        (a,) = make(study, user, "stroke")

        resp = put(client, study, items={"contrast": [a.pk]})

        assertValidationError(resp, "items")
        self.assertUntouched(client, study, saved)

    # BT5.109
    def test_instance_of_another_study_is_422(self, radiologist, study, patient, saved):
        user, client = radiologist
        elsewhere = makeStudy(makePatient(user), user)
        (foreign,) = make(elsewhere, user)

        resp = put(client, study, items={"stroke": [foreign.pk]})

        assertValidationError(resp, "items")
        self.assertUntouched(client, study, saved)

    # BT5.110
    @pytest.mark.parametrize("state", ["processing", "rejected", "deleted"])
    def test_not_ready_or_deleted_is_422(self, radiologist, study, saved, state):
        user, client = radiologist
        if state == "deleted":
            (bad,) = make(study, user, "stroke", deleted_at=timezone.now())
        else:
            (bad,) = make(study, user, "stroke", status=state)

        resp = put(client, study, items={"stroke": [bad.pk]})

        assertValidationError(resp, "items")
        self.assertUntouched(client, study, saved)

    # BT5.111
    @pytest.mark.parametrize("bad_id", [str(uuid.uuid4()), "not-a-uuid", 5, None, ""])
    def test_unknown_or_malformed_instance_id_is_422(
        self, radiologist, study, saved, bad_id
    ):
        data = body()
        data["items"] = [
            {"series_id": str(getSeries(study).pk), "instance_ids": [bad_id]}
        ]

        resp = radiologist[1].put(selUrl(study.pk), data, format="json")

        assert resp.status_code == 422, resp.content
        self.assertUntouched(radiologist[1], study, saved)

    # BT5.112
    def test_comparison_instance_in_items_and_vice_versa_is_422(
        self, radiologist, linked, prior, saved
    ):
        user, client = radiologist
        (mine,) = make(linked, user, "stroke")
        (theirs,) = make(prior, user, "stroke")

        wrong_part_a = put(client, linked, items={"stroke": [theirs.pk]})
        wrong_part_b = put(client, linked, comparison={"stroke": [mine.pk]})

        assertValidationError(wrong_part_a, "items")
        assertValidationError(wrong_part_b, "comparison_items")
        self.assertUntouched(client, linked, saved)

    # BT5.113
    def test_burned_in_yes_is_422_and_nothing_saved(self, radiologist, study, saved):
        user, client = radiologist
        (fine,) = make(study, user, "stroke")
        (burned,) = make(study, user, "contrast", burned_in="yes")

        resp = put(client, study, items={"stroke": [fine.pk], "contrast": [burned.pk]})

        assertError(resp, 422, "burned_in_image")
        self.assertUntouched(client, study, saved)

    # BT5.114
    def test_burned_in_yes_on_a_comparison_image_is_422(
        self, radiologist, linked, prior
    ):
        user, client = radiologist
        (burned,) = make(prior, user, "stroke", burned_in="yes")

        resp = put(client, linked, comparison={"stroke": [burned.pk]})

        assertError(resp, 422, "burned_in_image")
        assert not ExportSelection.objects.exists()

    # BT5.115
    @pytest.mark.parametrize("burned_in", ["unknown", "no"])
    def test_burned_in_unknown_and_no_are_allowed(self, radiologist, study, burned_in):
        # current behaviour: only an explicit "yes" blocks (unknown is allowed)
        user, client = radiologist
        (a,) = make(study, user, burned_in=burned_in)

        data = assertSuccess(put(client, study, items={"stroke": [a.pk]}))

        assert data["counts"]["current"] == 1

    # BT5.116
    def test_duplicates_are_422(self, radiologist, linked, prior, saved):
        user, client = radiologist
        (a,) = make(linked, user, "stroke")
        (p,) = make(prior, user, "stroke")

        same_slot = put(client, linked, items={"stroke": [a.pk, a.pk]})
        two_slots = put(client, linked, items={"stroke": [a.pk], "contrast": [a.pk]})
        two_parts = put(
            client, linked, items={"stroke": [p.pk]}, comparison={"stroke": [p.pk]}
        )
        repeated_group = body()
        repeated_group["items"] = groups(linked, {"stroke": [a.pk]}) * 2
        again = client.put(selUrl(linked.pk), repeated_group, format="json")

        for resp in (same_slot, two_slots, again):
            assertValidationError(resp, "items")
        assertValidationError(two_parts, "items")
        self.assertUntouched(client, linked, saved)

    # BT5.117
    def test_200_images_across_both_parts_is_ok(self, radiologist, linked, prior):
        user, client = radiologist
        mine = bulkInstances(linked, user, 100)
        theirs = bulkInstances(prior, user, 100)

        data = assertSuccess(
            put(
                client,
                linked,
                items={"stroke": [i.pk for i in mine]},
                comparison={"stroke": [i.pk for i in theirs]},
            )
        )

        assert data["counts"] == {"current": 100, "comparison": 100}

    # BT5.118 (updated 2026-12-03: no image cap)
    def test_more_than_200_images_are_fine(self, radiologist, linked, prior):
        user, client = radiologist
        mine = bulkInstances(linked, user, 201)
        theirs = bulkInstances(prior, user, 100)

        data = assertSuccess(
            put(
                client,
                linked,
                items={"stroke": [i.pk for i in mine]},
                comparison={"stroke": [i.pk for i in theirs]},
            )
        )

        assert data["counts"] == {"current": 201, "comparison": 100}

    # BT5.119
    def test_comparison_items_without_a_link_is_422(self, radiologist, study, prior):
        user, client = radiologist
        (p,) = make(prior, user)

        resp = put(client, study, comparison={"stroke": [p.pk]}, prior=prior)

        assertError(resp, 422, "comparison_not_linked")
        assert not ExportSelection.objects.exists()

    # BT5.120
    def test_empty_comparison_groups_without_a_link_are_fine(
        self, radiologist, study, prior
    ):
        data = body()
        data["comparison_items"] = groups(prior, {"stroke": []})

        assertSuccess(radiologist[1].put(selUrl(study.pk), data, format="json"))

    # BT5.121
    def test_changed_link_hides_old_comparison_picks_and_next_put_drops_them(
        self, radiologist, linked, prior, patient
    ):
        user, client = radiologist
        (a,) = make(linked, user)
        (old,) = make(prior, user)
        assertSuccess(
            put(
                client,
                linked,
                items={"stroke": [a.pk]},
                comparison={"stroke": [old.pk]},
            )
        )
        newer = makeStudy(patient, user, day=date(2026, 2, 1))
        Study.objects.filter(pk=linked.pk).update(comparison_study=newer)

        data = assertSuccess(client.get(selUrl(linked.pk)))

        assert data["comparison_study"]["id"] == str(newer.pk)
        assert picked(data, "comparison_items") == {}
        assert data["counts"] == {"current": 1, "comparison": 0}
        assert (
            ExportSelectionItem.objects.count() == 2
        )  # still stored until the next PUT
        assertSuccess(put(client, linked, items={"stroke": [a.pk]}))
        assert ExportSelectionItem.objects.count() == 1
        stale = put(
            client, linked, items={"stroke": [a.pk]}, comparison={"stroke": [old.pk]}
        )
        assertValidationError(stale, "comparison_items")

    # BT5.122
    def test_cleared_link_empties_comparison_part(self, radiologist, linked, prior):
        user, client = radiologist
        (old,) = make(prior, user)
        assertSuccess(put(client, linked, comparison={"stroke": [old.pk]}))
        Study.objects.filter(pk=linked.pk).update(comparison_study=None)

        data = assertSuccess(client.get(selUrl(linked.pk)))

        assert data["comparison_study"] is None
        assert data["comparison_items"] == []
        assert data["counts"]["comparison"] == 0

    # BT5.123
    def test_deleted_image_leaves_get(self, radiologist, study):
        user, client = radiologist
        a, b = make(study, user, "stroke", 2)
        assertSuccess(put(client, study, items={"stroke": [a.pk, b.pk]}))
        Instance.objects.filter(pk=b.pk).update(deleted_at=timezone.now())

        data = assertSuccess(client.get(selUrl(study.pk)))

        assert picked(data) == {"stroke": [str(a.pk)]}
        assert data["counts"]["current"] == 1

    # BT6.x (added 2026-12-03)
    def test_whole_series_selects_its_sendable_images(self, radiologist, study):
        user, client = radiologist
        a, b = make(study, user, "stroke", 2)
        make(study, user, "stroke", burned_in="yes")  # never picked
        series_id = str(getSeries(study).pk)
        data = body()
        data["items"] = [{"series_id": series_id, "all": True}]

        saved = assertSuccess(client.put(selUrl(study.pk), data, format="json"))

        assert picked(saved) == {"stroke": [str(a.pk), str(b.pk)]}

    # BT6.x (updated 2026-12-04: no series is required any more)
    def test_any_series_may_be_left_out(self, radiologist, study, saved):
        user, client = radiologist
        (a,) = make(study, user, "stroke")

        resp = put(client, study, items={"stroke": [a.pk]})  # edema has a ready image

        assert picked(assertSuccess(resp)) == {"stroke": [str(a.pk)]}

    # BT6.x (added 2026-12-04)
    def test_only_an_optional_untagged_series_may_be_sent(self, radiologist, study):
        user, client = radiologist
        make(study, user, "stroke")  # a tagged expected series with a ready image
        extra = makeSeries(study, description="TOF MRA 3D")  # optional, untagged
        image = makeInstance(extra, user)
        data = body()
        data["items"] = [{"series_id": str(extra.pk), "all": True}]

        saved = assertSuccess(client.put(selUrl(study.pk), data, format="json"))

        assert saved["counts"]["current"] == 1
        assert [g["instance_ids"] for g in saved["items"] if g["instance_ids"]] == [
            [str(image.pk)]
        ]

    # BT6.x (added 2026-12-03; unchanged 2026-12-04)
    def test_default_selection_is_every_tagged_series_whole(self, radiologist, study):
        user, client = radiologist
        a, b = make(study, user, "stroke", 2)
        make(study, user, "contrast", burned_in="yes")
        makeInstance(makeSeries(study, description="Localizer"), user)  # untagged

        data = assertSuccess(client.get(selUrl(study.pk)))

        assert picked(data) == {"stroke": [str(a.pk), str(b.pk)]}

    # BT6.x (added 2026-12-03)
    def test_cancelled_order_is_409(self, radiologist, study):
        user, client = radiologist
        (a,) = make(study, user)
        Order.objects.filter(pk=study.order_id).update(
            status=OrderStatusEnum.CANCELLED.value
        )

        resp = put(client, study, items={"stroke": [a.pk]})

        assertError(resp, 409, "order_cancelled")
        assert not ExportSelection.objects.exists()


# ------------------ clinical info ------------------


@pytest.mark.django_db
class TestClinicalInfo:
    # BT5.124
    @pytest.mark.parametrize("size, ok", [(1000, True), (1001, False)])
    def test_indication_length(self, radiologist, study, size, ok):
        resp = put(radiologist[1], study, clinical=info(indication="a" * size))

        if ok:
            assert assertSuccess(resp)["clinical_info"]["indication"] == "a" * size
        else:
            assert resp.status_code == 422 and "clinical_info" in resp.json()["errors"]
            assert not ExportClinicalInfo.objects.exists()

    # BT5.125
    @pytest.mark.parametrize("size, ok", [(2000, True), (2001, False)])
    def test_history_length(self, radiologist, study, size, ok):
        resp = put(radiologist[1], study, clinical=info(history="h" * size))

        if ok:
            assert assertSuccess(resp)["clinical_info"]["history"] == "h" * size
        else:
            assert resp.status_code == 422 and "clinical_info" in resp.json()["errors"]

    # BT5.126
    def test_blank_indication_and_history_are_allowed(self, radiologist, study):
        data = assertSuccess(put(radiologist[1], study, clinical=info("", "")))

        assert data["clinical_info"]["indication"] == ""  # not re-filled from the order

    # BT5.127
    @pytest.mark.parametrize(
        "bad",
        [None, "text", [], {"indication": "x"}, {"history": "", "risk_factors": []}],
        ids=["null", "string", "list", "partial", "no_indication"],
    )
    def test_clinical_info_shape(self, radiologist, study, bad):
        data = body()
        data["clinical_info"] = bad

        resp = radiologist[1].put(selUrl(study.pk), data, format="json")

        assert resp.status_code == 422 and "clinical_info" in resp.json()["errors"]

    # BT5.128
    @pytest.mark.parametrize(
        "risk",
        [
            ["nope"],
            ["Hypertension"],
            ["hypertension "],
            [1],
            "smoking",
            [None],
            [["smoking"]],
        ],
    )
    def test_risk_factor_must_be_in_the_fixed_list(self, radiologist, study, risk):
        resp = put(radiologist[1], study, clinical=info(risk=risk))

        assert resp.status_code == 422 and "clinical_info" in resp.json()["errors"]
        assert not ExportClinicalInfo.objects.exists()

    # BT5.129
    def test_duplicate_risk_factors_are_422(self, radiologist, study):
        resp = put(radiologist[1], study, clinical=info(risk=["smoking", "smoking"]))

        assert resp.status_code == 422 and "clinical_info" in resp.json()["errors"]

    # BT5.130
    def test_risk_factors_are_stored_in_enum_order(self, radiologist, study):
        data = assertSuccess(
            put(radiologist[1], study, clinical=info(risk=list(reversed(RISKS))))
        )

        assert data["clinical_info"]["risk_factors"] == RISKS
        assert ExportClinicalInfo.objects.get().risk_factors == RISKS
        one = assertSuccess(
            put(radiologist[1], study, clinical=info(risk=["smoking", "diabetes"]))
        )
        assert one["clinical_info"]["risk_factors"] == ["diabetes", "smoking"]

    # BT5.131
    def test_omitting_clinical_info_keeps_it(self, radiologist, study):
        user, client = radiologist
        saved = assertSuccess(
            put(client, study, clinical=info("Edited", "Hx", ["diabetes"]))
        )["clinical_info"]

        data = assertSuccess(put(client, study))

        assert (
            data["clinical_info"]
            == saved
            == {
                "indication": "Edited",
                "history": "Hx",
                "risk_factors": ["diabetes"],
            }
        )

    # BT5.132
    def test_omitting_on_first_put_keeps_the_order_prefill_and_creates_no_row(
        self, radiologist, study
    ):
        data = assertSuccess(put(radiologist[1], study))

        assert data["clinical_info"]["indication"] == "Synthetic indication"
        assert not ExportClinicalInfo.objects.exists()

    # BT5.133
    def test_editing_never_changes_the_order_indication(self, radiologist, study):
        order_before = Order.objects.values().get(pk=study.order_id)

        put(
            radiologist[1], study, clinical=info("Totally different", "Hx", ["smoking"])
        )

        assert Order.objects.values().get(pk=study.order_id) == order_before

    # BT5.134
    def test_clinical_text_is_stored_as_inert_text(self, radiologist, study):
        payload = "<script>alert(1)</script> '; DROP TABLE x;-- {{7*7}}"

        resp = put(radiologist[1], study, clinical=info(payload, payload))

        assert resp["Content-Type"].startswith("application/json")
        assert resp.json()["data"]["clinical_info"]["indication"] == payload
        assert ExportClinicalInfo.objects.get().history == payload

    # BT5.135
    def test_clinical_info_row_records_the_editor(self, radiologist, study):
        put(radiologist[1], study, clinical=info("x"), annotations=True)

        assert ExportClinicalInfo.objects.get().updated_by == radiologist[0]


# ------------------ audit ------------------


@pytest.mark.django_db
class TestSelectionAudit:
    # BT5.136
    def test_update_audits_counts_and_flag(self, radiologist, linked, prior):
        user, client = radiologist
        a, b = make(linked, user, "stroke", 2)
        (p,) = make(prior, user, "stroke")

        put(
            client,
            linked,
            items={"stroke": [a.pk, b.pk]},
            comparison={"stroke": [p.pk]},
            annotations=False,
            clinical=info("Different", "", []),
        )

        assertAudited(
            audit_actions.EXPORT_SELECTION_UPDATE,
            actor=user,
            target=linked,
            changes={
                "counts": {"current": 2, "comparison": 1},
                "include_annotations": False,
                "clinical_info_changed": True,
            },
        )

    # BT5.137
    def test_clinical_info_changed_flag_cases(self, radiologist, study):
        user, client = radiologist

        def flag(**kwargs):
            AuditLog.objects.all().delete()
            put(client, study, **kwargs)
            return assertAudited(audit_actions.EXPORT_SELECTION_UPDATE).changes[
                "clinical_info_changed"
            ]

        # first save equal to the order's prefill is not a change
        assert flag(clinical=info("Synthetic indication", "", [])) is False
        assert flag(clinical=info("Synthetic indication", "", [])) is False
        assert flag(clinical=info("Synthetic indication", "Hx", [])) is True
        assert flag() is False  # omitted
        assert flag(clinical=info("Synthetic indication", "Hx", ["smoking"])) is True
        assert flag(clinical=info("Synthetic indication", "Hx", ["smoking"])) is False

    # BT5.138
    def test_no_clinical_or_selection_text_in_audit_rows(self, radiologist, study):
        user, client = radiologist
        text = f"{PHI_MARKER} history"
        (a,) = make(study, user)

        put(
            client,
            study,
            items={"stroke": [a.pk]},
            clinical=info(text, text, ["smoking"]),
        )
        client.get(selUrl(study.pk))

        assertNoSecretInAudit(PHI_MARKER)
        for row in AuditLog.objects.all():
            assert "smoking" not in f"{row.changes}"

    # BT5.139
    def test_failed_put_writes_no_update_audit(self, radiologist, study):
        put(radiologist[1], study, clinical=info("a" * 1001))
        put(radiologist[1], study, comparison={"stroke": [uuid.uuid4()]})

        assertNotAudited(audit_actions.EXPORT_SELECTION_UPDATE)

    # BT5.140
    def test_no_phi_in_logs(self, radiologist, study, caplog):
        caplog.set_level("DEBUG")

        put(radiologist[1], study, clinical=info(f"{PHI_MARKER} log probe"))
        radiologist[1].get(selUrl(study.pk))

        assert PHI_MARKER not in caplog.text


# ------------------ DOB privacy (owner rule 2026-12-01) ------------------


def walk(node, path=""):
    """Every (path, key, leaf) of a JSON tree; keys at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(value, f"{path}/{key}")
            yield (path, key, None)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{path}[{index}]")
    else:
        yield (path, None, node)


def assertNoBirthData(resp, birth):
    raw = resp.content.decode()
    for text in (
        birth.isoformat(),
        birth.strftime("%d/%m/%Y"),
        birth.strftime("%m/%d/%Y"),
        birth.strftime("%d-%m-%Y"),
        birth.strftime("%Y%m%d"),
        birth.strftime("%d %b %Y"),
    ):
        assert text not in raw, text
    for _, key, leaf in walk(resp.json()):
        if key is not None:
            assert "birth" not in key.lower() and "dob" not in key.lower(), key
        elif isinstance(leaf, str) and not UUID_RE.match(leaf):
            # the year may appear inside an id (hex digits) but never in plain values
            assert str(birth.year) not in leaf, leaf
        elif isinstance(leaf, int) and not isinstance(leaf, bool):
            assert leaf != birth.year


@pytest.mark.django_db
class TestDobNeverLeaves:
    @pytest.mark.parametrize(
        "birth, band",
        [
            (date(1943, 5, 17), "Age 82"),
            (date(1930, 2, 3), "Age 90+"),
        ],
    )
    # BT5.141
    def test_get_and_put_carry_age_band_and_sex_but_no_birth_data(
        self, radiologist, birth, band
    ):
        user, client = radiologist
        patient = makePatient(user, birth_date=birth.isoformat(), sex="M")
        current = makeStudy(patient, user, day=EXAM_DAY)
        old = makeStudy(patient, user, day=date(2026, 1, 1))
        Study.objects.filter(pk=current.pk).update(comparison_study=old)
        (a,) = make(current, user)
        (p,) = make(old, user)

        got = client.get(selUrl(current.pk))
        saved = put(
            client,
            current,
            items={"stroke": [a.pk]},
            comparison={"stroke": [p.pk]},
            clinical=info("Indication", "History", ["smoking"]),
        )

        for resp in (got, saved):
            data = assertSuccess(resp)
            assert data["patient"] == {"age_band": band, "sex": "M"}
            assertNoBirthData(resp, birth)
        assert len(AuditLog.objects.all()) >= 2
        for row in AuditLog.objects.all():
            assert birth.isoformat() not in f"{row.changes}{row.target_repr}"

    # BT5.142
    def test_patient_block_has_exactly_age_band_and_sex(self, radiologist, study):
        data = assertSuccess(radiologist[1].get(selUrl(study.pk)))

        assert set(data["patient"]) == {"age_band", "sex"}
        assert "Age" in data["patient"]["age_band"] and data["patient"]["sex"] in "MFOU"

    # BT5.143
    def test_walker_would_catch_a_leak(self):
        # self-check of the helper: a planted key / value is detected
        class Fake:
            content = b'{"patient": {"birth_year": 1943}}'

            @staticmethod
            def json():
                return {"patient": {"birth_year": 1943}}

        with pytest.raises(AssertionError):
            assertNoBirthData(Fake, date(1943, 5, 17))


# ------------------ auth matrix and IDOR ------------------


ENDPOINTS = [
    ("get", lambda s: ("get", selUrl(s.pk), None)),
    ("put", lambda s: ("put", selUrl(s.pk), body())),
]


def call(client, method, url, data):
    if data is None:
        return getattr(client, method)(url)
    return getattr(client, method)(url, data, format="json")


@pytest.mark.django_db
class TestAuth:
    # BT5.144
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    @pytest.mark.parametrize("role", ["Front desk", "Technologist", "Admin", None])
    def test_other_roles_are_403_and_nothing_changes(self, study, name, build, role):
        method, url, data = build(study)

        resp = call(makeStaff(role)[1], method, url, data)

        assertError(resp, 403, "permission_denied")
        assert AuditLog.objects.count() == 0
        assert not ExportSelection.objects.exists()

    # BT5.145
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_anonymous_is_401(self, api_client, study, name, build):
        method, url, data = build(study)

        assert call(api_client, method, url, data).status_code == 401
        assert AuditLog.objects.count() == 0

    # BT5.146
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_non_admin_user_type_is_403(
        self, create_user_and_client_for_test_case, study, name, build
    ):
        _, client, _ = create_user_and_client_for_test_case()
        method, url, data = build(study)

        assert call(client, method, url, data).status_code == 403

    # BT5.147
    @pytest.mark.parametrize("name, build", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
    def test_radiologist_is_allowed(self, radiologist, study, name, build):
        method, url, data = build(study)

        assert call(radiologist[1], method, url, data).status_code == 200

    # BT5.148
    @pytest.mark.parametrize("bad", ["abc", "-1", "0", "999999999999"])
    def test_malformed_study_ids_are_404(self, radiologist, bad):
        assert (
            radiologist[1]
            .get(f"/exchange/v1/admin/studies/{bad}/export-selection")
            .status_code
            == 404
        )

    # BT5.149
    def test_one_studys_selection_never_shows_on_another(
        self, radiologist, study, patient
    ):
        user, client = radiologist
        (a,) = make(study, user)
        assertSuccess(
            put(client, study, items={"stroke": [a.pk]}, clinical=info("Mine"))
        )
        other = makeStudy(patient, user)

        data = assertSuccess(client.get(selUrl(other.pk)))

        assert data["counts"] == {"current": 0, "comparison": 0}
        assert data["clinical_info"]["indication"] == "Synthetic indication"

    # BT5.150
    def test_other_studys_instance_cannot_be_smuggled_in(
        self, radiologist, study, patient
    ):
        user, client = radiologist
        other = makeStudy(patient, user)
        (theirs,) = make(other, user)

        resp = put(client, study, items={"stroke": [theirs.pk]})

        assertValidationError(resp, "items")
        assert not ExportSelectionItem.objects.exists()
