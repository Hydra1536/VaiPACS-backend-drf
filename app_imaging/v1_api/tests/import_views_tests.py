"""Import by accession and the Mismatch attach (minimal; the full suite comes later).
Synthetic data only."""

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from app_audit import actions as audit_actions
from app_audit.models import AuditStatus
from app_audit.test_utils import assertAudited
from app_imaging.models import Instance, Series, UnmatchedStudy
from app_imaging.test_utils import makeDicomBytes, makeStudy
from app_ris.test_utils import makePatient
from utils_common.test_utils import assertError, assertSuccess

IMPORT_URL = reverse("app_imaging:v1:admin-import")


def importFile(client, content):
    return client.post(
        IMPORT_URL,
        {"file": SimpleUploadedFile("scan.dcm", content)},
        format="multipart",
    )


def attachUrl(pk):
    return reverse("app_imaging:v1:admin-unmatched-attach", kwargs={"pk": pk})


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0], tagged=False)


@pytest.mark.django_db
class TestImport:
    def test_matched_by_accession_joins_the_orders_study(self, tech, patient, study):
        user, client = tech
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(client, content), 202)

        assert data["result"] == "matched"
        assert data["study_id"] == str(study.pk)
        assert data["accession"] == study.order.accession_number
        instance = Instance.objects.get(pk=data["instance_id"])
        assert instance.study == study and instance.status == "processing"
        assert not UnmatchedStudy.objects.exists()
        assertAudited(audit_actions.INSTANCE_UPLOAD, actor=user, target=instance)

    def test_unknown_accession_goes_to_mismatch(self, tech, patient):
        user, client = tech
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="EXT-UNKNOWN")

        data = assertSuccess(importFile(client, content), 202)

        assert data == {
            "result": "unmatched",
            "unmatched_id": data["unmatched_id"],
            "reason": "no_order",
        }
        unmatched = UnmatchedStudy.objects.get(pk=data["unmatched_id"])
        assert unmatched.patient_id == patient.mrn
        stored = unmatched.instances.get()
        assert stored.file_key.startswith(f"unmatched/{unmatched.pk}/")
        assert default_storage.exists(stored.file_key)
        assert not Instance.objects.exists()
        assertAudited(audit_actions.UNMATCHED_RECEIVE, actor=user, target=unmatched)

    def test_wrong_patient_id_goes_to_mismatch(self, tech, study):
        _, client = tech
        content = makeDicomBytes(
            patient_id="OTHER-MRN", AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(client, content), 202)

        assert data["result"] == "unmatched"
        assert data["reason"] == "patient_mismatch"
        assert not Instance.objects.exists()

    def test_files_of_one_study_share_a_mismatch_row(self, tech, patient):
        _, client = tech
        study_uid = "1.2.826.0.1.3680043.8.498.1"
        for _ in range(2):
            content = makeDicomBytes(
                patient_id=patient.mrn, AccessionNumber="EXT-1", study_uid=study_uid
            )
            assertSuccess(importFile(client, content), 202)

        assert UnmatchedStudy.objects.get().instances.count() == 2

    def test_not_dicom_is_422(self, tech):
        assertError(importFile(tech[1], b"not a dicom file"), 422, "invalid_dicom")
        assert not UnmatchedStudy.objects.exists()


def importSeries(client, study, description, procedure_patient):
    content = makeDicomBytes(
        patient_id=procedure_patient.mrn,
        AccessionNumber=study.order.accession_number,
        SeriesDescription=description,
    )
    return Series.objects.get(
        pk=assertSuccess(importFile(client, content), 202)["series_id"]
    )


@pytest.mark.django_db
class TestAutoTag:
    """A new series whose SeriesDescription is an expected label of the order's
    procedure is tagged to that slot while it is free (2026-12-04)."""

    @pytest.mark.parametrize("description", ["AX SWAN", "  ax swan  ", "Ax Swan"])
    def test_expected_label_is_tagged_trimmed_and_case_insensitive(
        self, tech, patient, study, description
    ):
        series = importSeries(tech[1], study, description, patient)

        assert series.slot == "hemorrhage"
        assert series.description == description.strip()

    def test_optional_and_unknown_labels_stay_untagged(self, tech, patient, study):
        for description in ("TOF MRA 3D", "AX SWAN 2", ""):
            assert importSeries(tech[1], study, description, patient).slot is None

    def test_a_taken_slot_is_never_moved(self, tech, patient):
        study = makeStudy(patient, tech[0])  # the 6 slots are tagged already
        before = dict(study.series.values_list("slot", "id"))

        series = importSeries(tech[1], study, "AX SWAN", patient)

        assert series.slot is None
        assert dict(study.series.exclude(pk=series.pk).values_list("slot", "id")) == (
            before
        )

    def test_second_series_with_the_same_label_stays_untagged(
        self, tech, patient, study
    ):
        first = importSeries(tech[1], study, "AX T2", patient)
        second = importSeries(tech[1], study, "AX T2", patient)

        assert (first.slot, second.slot) == ("vessels", None)

    def test_labels_of_the_orders_procedure_only(self, tech, patient):
        study = makeStudy(patient, tech[0], tagged=False, procedure="xray_chest")

        assert importSeries(tech[1], study, "PA view", patient).slot == "pa"
        assert importSeries(tech[1], study, "AX SWAN", patient).slot is None

    def test_attach_tags_too(self, tech, patient, study):
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber="EXT-TAG", SeriesDescription="AX T2"
        )
        unmatched = assertSuccess(importFile(tech[1], content), 202)["unmatched_id"]

        assertSuccess(
            tech[1].post(
                attachUrl(unmatched), {"order_id": str(study.order_id)}, format="json"
            )
        )

        assert study.series.get().slot == "vessels"


@pytest.mark.django_db
class TestAttach:
    @pytest.fixture
    def unmatched(self, tech, patient):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="EXT-2")
        data = assertSuccess(importFile(tech[1], content), 202)
        return UnmatchedStudy.objects.get(pk=data["unmatched_id"])

    def test_attach_to_another_patients_order_is_409(self, tech, unmatched):
        user, client = tech
        other = makeStudy(makePatient(user), user, tagged=False)

        resp = client.post(
            attachUrl(unmatched.pk), {"order_id": str(other.order_id)}, format="json"
        )

        assertError(resp, 409, "patient_mismatch")
        assert UnmatchedStudy.objects.filter(pk=unmatched.pk).exists()
        assert not Instance.objects.exists()
        assertAudited(
            audit_actions.UNMATCHED_ATTACH,
            AuditStatus.FAILED,
            changes={"reason": "patient_mismatch"},
        )

    def test_attach_moves_the_files_into_the_study(self, tech, study, unmatched):
        user, client = tech
        file_key = unmatched.instances.get().file_key

        resp = client.post(
            attachUrl(unmatched.pk), {"order_id": str(study.order_id)}, format="json"
        )

        data = assertSuccess(resp)
        assert data["study_id"] == str(study.pk) and data["instance_count"] == 1
        instance = Instance.objects.get()
        assert instance.study == study and instance.status == "processing"
        assert not UnmatchedStudy.objects.filter(pk=unmatched.pk).exists()
        assert default_storage.exists(instance.dicom_key)
        # the unmatched copy goes only after commit (never in a test transaction)
        assert default_storage.exists(file_key)
        assertAudited(audit_actions.UNMATCHED_ATTACH, actor=user)

    def test_radiologist_cannot_attach(self, radiologist, study, unmatched):
        resp = radiologist[1].post(
            attachUrl(unmatched.pk), {"order_id": str(study.order_id)}, format="json"
        )

        assertError(resp, 403, "permission_denied")
