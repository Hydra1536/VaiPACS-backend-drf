"""Order `procedure` (seeded ProcedureEnum): create, validation, payloads, study,
search."""

import pytest
from django.urls import reverse

from app_imaging.enums import PROCEDURE_SERIES
from app_imaging.models import Series, Study
from app_ris.enums import PROCEDURE_LABELS, ProcedureEnum
from app_ris.models import Order
from app_ris.test_utils import assertWorklistPage, makePatient, makeStaff
from utils_common.test_utils import (
    assertError,
    assertSuccess,
    assertValidationError,
)

CREATE_URL = "app_ris:v1:admin-order-create"
PROCEDURES = ProcedureEnum.getValues()
SERIES_COUNTS = {
    "mri_brain_stroke": 6,
    "mri_brain_routine": 4,
    "ct_head": 4,
    "xray_chest": 2,
    "mri_spine": 4,
}


@pytest.fixture
def desk(db):
    return makeStaff("Front desk")


@pytest.fixture
def patient(desk):
    return makePatient(desk[0])


def orderBody(patient, **overrides):
    body = {
        "patient_id": str(patient.pk),
        "priority": "routine",
        "clinical_indication": "Synthetic indication",
        "referring_physician": "Dr. Test",
    }
    body.update(overrides)
    return body


def create(client, patient, **overrides):
    return client.post(
        reverse(CREATE_URL), orderBody(patient, **overrides), format="json"
    )


@pytest.mark.django_db
class TestCreateWithProcedure:
    def test_default_procedure_is_the_stroke_protocol(self, desk, patient):
        data = assertSuccess(create(desk[1], patient), 201)

        assert data["procedure"] == "mri_brain_stroke"
        assert data["procedure_label"] == "MRI Brain: stroke protocol"
        # series come from uploads; the procedure's 6 are expected, not pre-created
        assert not Series.objects.filter(study_id=data["study_id"]).exists()

    @pytest.mark.parametrize("procedure", PROCEDURES)
    def test_each_procedure_creates_its_empty_study(self, desk, patient, procedure):
        data = assertSuccess(create(desk[1], patient, procedure=procedure), 201)

        order = Order.objects.get(pk=data["id"])
        assert data["procedure"] == order.procedure == procedure
        assert data["procedure_label"] == PROCEDURE_LABELS[procedure]
        study = Study.objects.get(order=order)
        assert data["study_id"] == str(study.pk)
        assert study.study_instance_uid and not study.series.exists()

    def test_series_counts_table_matches_the_owner_spec(self):
        assert {p: len(s) for p, s in PROCEDURE_SERIES.items()} == SERIES_COUNTS

    @pytest.mark.parametrize(
        "value",
        [
            "nope",
            "CT_HEAD",  # case matters
            "ct_head ",
            "",
            None,
            0,
            ["ct_head"],
            {"a": 1},
            "' OR '1'='1",
            "<script>alert(1)</script>",
            "../../etc/passwd",
            "ct_head\x00",
        ],
    )
    def test_unknown_or_malformed_procedure_is_422_and_nothing_saved(
        self, desk, patient, value
    ):
        resp = create(desk[1], patient, procedure=value)

        assertValidationError(resp, "procedure")
        assert not Order.objects.exists() and not Study.objects.exists()

    def test_unknown_procedure_error_is_not_reflected_raw(self, desk, patient):
        resp = create(desk[1], patient, procedure="<script>alert(1)</script>")

        assert "<script>" not in resp.content.decode().replace('"<script>', "")
        assert resp["Content-Type"].startswith("application/json")

    def test_an_invalid_procedure_does_not_burn_a_ris_number(self, desk, patient):
        create(desk[1], patient, procedure="nope")

        data = assertSuccess(create(desk[1], patient), 201)

        assert data["ris_number"] == "RIS-000001"

    def test_idempotent_replay_with_a_different_procedure_is_409(self, desk, patient):
        headers = {"HTTP_IDEMPOTENCY_KEY": "synthetic-proc-key"}
        url = reverse(CREATE_URL)

        first = desk[1].post(
            url, orderBody(patient, procedure="ct_head"), format="json", **headers
        )
        second = desk[1].post(
            url, orderBody(patient, procedure="xray_chest"), format="json", **headers
        )

        assertSuccess(first, 201)
        assertError(second, 409, "idempotency_conflict")
        assert Order.objects.count() == 1

    def test_procedure_cannot_be_changed_by_cancel_body(self, desk, patient):
        data = assertSuccess(create(desk[1], patient, procedure="ct_head"), 201)

        resp = desk[1].post(
            reverse("app_ris:v1:admin-order-cancel", kwargs={"pk": data["id"]}),
            {"reason": "Synthetic", "version": 1, "procedure": "mri_spine"},
            format="json",
        )

        assert resp.status_code == 200, resp.content
        assert Order.objects.get().procedure == "ct_head"

    @pytest.mark.parametrize("procedure", PROCEDURES)
    def test_detail_and_worklist_carry_procedure_and_label(
        self, desk, patient, procedure
    ):
        data = assertSuccess(create(desk[1], patient, procedure=procedure), 201)

        detail = assertSuccess(
            desk[1].get(
                reverse("app_ris:v1:admin-order-detail", kwargs={"pk": data["id"]})
            )
        )
        rows = assertWorklistPage(desk[1].get(reverse("app_ris:v1:admin-worklist")))

        assert detail["procedure"] == rows[0]["procedure"] == procedure
        assert detail["procedure_label"] == rows[0]["procedure_label"]
        assert detail["procedure_label"] == PROCEDURE_LABELS[procedure]


@pytest.mark.django_db
class TestWorklistSearchByProcedure:
    @pytest.mark.parametrize(
        "term, procedure",
        [
            ("Chest X-ray", "xray_chest"),
            ("ct head", "ct_head"),
            ("SPINE", "mri_spine"),
            ("xray_chest", "xray_chest"),  # the stored value
            ("brain: routine", "mri_brain_routine"),
        ],
    )
    def test_q_finds_the_procedure_label_or_value(self, desk, patient, term, procedure):
        # search is per-word AND over every column: a "routine" priority would make
        # "brain: routine" match the stroke order too, so use another priority
        created = {
            p: assertSuccess(
                create(desk[1], patient, procedure=p, priority="urgent"), 201
            )["id"]
            for p in PROCEDURES
        }

        rows = assertWorklistPage(
            desk[1].get(reverse("app_ris:v1:admin-worklist"), {"q": term})
        )

        assert [r["id"] for r in rows] == [created[procedure]]
