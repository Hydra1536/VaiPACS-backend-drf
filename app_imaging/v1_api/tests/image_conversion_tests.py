"""Non-DICOM image uploads are rejected. Synthetic files only."""

import io

import pydicom
import pytest
from PIL import Image

from app_audit import actions as audit_actions
from app_audit.test_utils import assertNotAudited
from app_imaging.enums import PROCEDURE_SERIES
from app_imaging.models import Instance, Study
from app_imaging.test_utils import (
    makeDicomBytes,
    makeStudy,
    readStored,
    storedFileNames,
    uploadFile,
)
from utils_common.test_utils import assertError, assertSuccess


def imageBytes(fmt: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 6), (10, 200, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def upload(tech, study, django_capture_on_commit_callbacks):
    """POST one file to the study; processing runs (eager Celery) on commit."""

    def send(content, name="photo.png"):
        with django_capture_on_commit_callbacks(execute=True):
            return uploadFile(tech[1], study.pk, content, name=name)

    return send


@pytest.mark.django_db
class TestDicomOnlyUpload:
    @pytest.mark.parametrize(
        "fmt,name",
        [("PNG", "scan.dcm"), ("JPEG", "scan.dcm")],
        ids=["png", "jpeg"],
    )
    def test_non_dicom_images_are_rejected_without_side_effects(
        self, upload, study, fmt, name
    ):
        assertError(upload(imageBytes(fmt), name), 422, "invalid_dicom")
        assert not Instance.objects.exists() and storedFileNames() == []
        assert Study.objects.get(pk=study.pk).series.count() == len(
            PROCEDURE_SERIES[study.order.procedure]
        )  # no series made from a rejected file
        assertNotAudited(audit_actions.INSTANCE_UPLOAD)

    def test_dicom_is_stored_with_only_the_header_rewritten(self, upload, patient):
        content = makeDicomBytes(patient_id=patient.mrn, instance_number=3)

        data = assertSuccess(upload(content, "scan.png"), 202)
        instance = Instance.objects.get(pk=data["instance_id"])

        stored = pydicom.dcmread(io.BytesIO(readStored(instance.dicom_key)))
        original = pydicom.dcmread(io.BytesIO(content))
        assert stored.PixelData == original.PixelData
        assert stored.SOPInstanceUID == original.SOPInstanceUID
        assert instance.status == "ready" and instance.instance_number == 3
