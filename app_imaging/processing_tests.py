"""processInstance / processInstanceNow (LLD §4.3): accept checks, header rewrite,
thumbnail, idempotency."""

import hashlib
import io
import logging
import uuid
from decimal import Decimal
from unittest import mock

import numpy as np
import pydicom
import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image
from pydicom.uid import generate_uid

from app_imaging.models import Instance
from app_imaging.synthetic.dicomio import corrupt, datasetToBytes
from app_imaging.test_utils import (
    NAME_MARKER,
    makeDataset,
    makeDicomBytes,
    makeFakeDicomBytes,
    makeMultiframeBytes,
    makeStudy,
    readStored,
)
from app_imaging.utils import storeUploadedInstance
from services.imaging_services import processInstance, processInstanceNow


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def series(study):
    return study.series.get(slot="stroke")


@pytest.fixture
def run(series, tech):
    """run(bytes, target=None) -> (final status, refreshed instance)."""

    def runOne(content, target=None):
        instance, _, error = storeUploadedInstance(
            target or series, SimpleUploadedFile("ignored.dcm", content), tech[0]
        )
        assert error is None
        final = processInstanceNow(instance.pk)
        instance.refresh_from_db()
        return final, instance

    return runOne


def pngArray(key):
    return np.asarray(Image.open(io.BytesIO(readStored(key))))


@pytest.mark.django_db
class TestReady:
    # BT2.40
    def test_ready_instance_fields_and_files(self, run, patient):
        final, instance = run(
            makeDicomBytes(patient_id=patient.mrn, rows=32, cols=48, instance_number=7)
        )

        assert final == "ready"
        assert instance.status == "ready" and instance.reject_reason is None
        assert (instance.rows, instance.columns) == (32, 48)
        assert instance.pixel_spacing_row_mm == Decimal("0.50000")
        assert instance.pixel_spacing_col_mm == Decimal("0.25000")
        assert instance.instance_number == 7 and instance.sort_key == 7
        assert instance.sop_instance_uid
        assert instance.png_key is None  # no full-size PNG any more
        assert default_storage.exists(instance.thumb_key)
        assert pngArray(instance.thumb_key).shape == (32, 48)  # never upscaled
        assert instance.thumb_key.endswith(f"{instance.pk}.thumb.png")
        assert instance.dicom_key.startswith(
            f"studies/{instance.study_id}/{instance.series_id}/{instance.pk}"
        )
        stored = readStored(instance.dicom_key)
        assert instance.sha256 == hashlib.sha256(stored).hexdigest()
        assert instance.size_bytes == len(stored)

    # BT2.41
    def test_thumbnail_long_edge_is_128(self, run, patient):
        _, instance = run(makeDicomBytes(patient_id=patient.mrn, rows=100, cols=400))

        assert pngArray(instance.thumb_key).shape == (32, 128)

    # BT2.42
    def test_default_window_is_min_max(self, run, patient):
        _, instance = run(makeDicomBytes(patient_id=patient.mrn))

        pixels = pngArray(instance.thumb_key)
        assert pixels[0, 0] == 0 and pixels[0, -1] == 255

    # BT2.43
    def test_window_tags_are_used(self, run, patient):
        # window 0..2000: the ramp (0..4000) is clipped to 255 from about column 16
        _, instance = run(
            makeDicomBytes(patient_id=patient.mrn, WindowCenter=1000, WindowWidth=2000)
        )

        pixels = pngArray(instance.thumb_key)
        assert pixels[0, 0] == 0 and pixels[0, -1] == 255
        assert pixels[0, 16] == 255  # 4000 * 16/31 ~ 2064 > 2000
        assert pixels[0, 8] < 255  # ~1032 -> ~131

    # BT2.44
    def test_monochrome1_is_inverted(self, run, patient):
        _, plain = run(makeDicomBytes(patient_id=patient.mrn))
        _, inverted = run(
            makeDicomBytes(
                patient_id=patient.mrn, PhotometricInterpretation="MONOCHROME1"
            )
        )

        total = pngArray(plain.thumb_key).astype(int) + pngArray(
            inverted.thumb_key
        ).astype(int)
        assert (total == 255).all()

    # BT2.45
    def test_thumbnail_has_no_metadata(self, run, patient):
        _, instance = run(makeDicomBytes(patient_id=patient.mrn))

        raw = readStored(instance.thumb_key)
        assert not any(chunk in raw for chunk in (b"tEXt", b"iTXt", b"zTXt", b"eXIf"))
        assert NAME_MARKER.encode() not in raw
        assert Image.open(io.BytesIO(raw)).info.get("text") is None

    # BT2.46
    @pytest.mark.parametrize(
        "tag, expected",
        [("YES", "yes"), ("NO", "no"), (None, "unknown"), ("MAYBE", "unknown")],
    )
    def test_burned_in_flag_is_kept_not_rejected(self, run, patient, tag, expected):
        final, instance = run(
            makeDicomBytes(patient_id=patient.mrn, BurnedInAnnotation=tag)
        )

        assert final == "ready" and instance.burned_in == expected

    # BT2.47
    def test_sort_key_falls_back_to_slice_location_then_upload_order(
        self, run, patient
    ):
        _, located = run(
            makeDicomBytes(
                patient_id=patient.mrn, InstanceNumber=None, SliceLocation=-2.5
            )
        )
        _, first = run(makeDicomBytes(patient_id=patient.mrn, InstanceNumber=None))
        _, second = run(makeDicomBytes(patient_id=patient.mrn, InstanceNumber=None))

        assert located.sort_key == -250
        assert (first.sort_key, second.sort_key) == (2, 3)  # earlier uploads + 1

    # BT2.48
    def test_stored_header_is_rewritten_to_the_order(self, run, patient, study):
        own_uid = study.study_instance_uid
        _, instance = run(
            makeDicomBytes(patient_id=patient.mrn.lower(), study_uid=generate_uid())
        )

        study.refresh_from_db()
        assert study.study_instance_uid == own_uid  # the file never changes it
        ds = pydicom.dcmread(io.BytesIO(readStored(instance.dicom_key)))
        assert ds.StudyInstanceUID == own_uid
        assert ds.PatientID == patient.mrn
        assert str(ds.PatientName) == f"{patient.last_name}^{patient.first_name}"
        assert ds.AccessionNumber == study.order.accession_number
        assert NAME_MARKER not in str(ds.PatientName)

    # BT2.49
    def test_bad_spacing_values_become_null(self, run, patient):
        _, instance = run(
            makeDicomBytes(patient_id=patient.mrn, PixelSpacing=[0, 99999])
        )

        assert instance.pixel_spacing_row_mm is None
        assert instance.pixel_spacing_col_mm is None

    # BT2.50
    def test_patient_id_match_ignores_case_and_spaces(self, run, patient):
        final, _ = run(makeDicomBytes(patient_id=f"  {patient.mrn.lower()} "))

        assert final == "ready"


REJECT_CASES = [
    (lambda p: makeDicomBytes(patient_id="OTHER-MRN"), "patient_mismatch"),
    (
        lambda p: makeMultiframeBytes(frames=2, encapsulated=True, patient_id=p.mrn),
        "multiframe_not_supported",  # updated 2026-12-04: only compressed cine
    ),
    (
        lambda p: datasetToBytes(
            corrupt(makeDataset(patient_id=p.mrn, WindowCenter=2000), "jpeg2000_syntax")
        ),
        "unsupported_transfer_syntax",
    ),
    (lambda p: makeFakeDicomBytes(), "invalid_dicom"),
    (lambda p: makeFakeDicomBytes(b"\xff" * 5000), "invalid_dicom"),
    (lambda p: makeDicomBytes(patient_id=p.mrn, SOPInstanceUID=None), "invalid_dicom"),
    (lambda p: makeDicomBytes(patient_id=p.mrn, PixelData=None), "render_failed"),
    (
        lambda p: makeDicomBytes(
            patient_id=p.mrn,
            SamplesPerPixel=3,
            PhotometricInterpretation="RGB",
            PlanarConfiguration=0,
        ),
        "render_failed",
    ),
]
REJECT_IDS = [
    "wrong_patient",
    "multiframe",
    "jpeg2000",
    "garbage",
    "binary_garbage",
    "no_sop_uid",
    "no_pixels",
    "colour",
]


@pytest.mark.django_db
class TestRejects:
    # BT2.51
    @pytest.mark.parametrize("make, reason", REJECT_CASES, ids=REJECT_IDS)
    def test_reject_reason(self, run, patient, make, reason):
        final, instance = run(make(patient))

        assert final == "rejected"
        assert instance.status == "rejected" and instance.reject_reason == reason
        assert instance.png_key is None and instance.thumb_key is None
        assert instance.sop_instance_uid is None  # a rejected row never holds the UID

    # BT2.52
    def test_duplicate_sop_uid_in_same_study_is_rejected(self, run, patient, study):
        content = makeDicomBytes(patient_id=patient.mrn)
        first, _ = run(content)
        other_series = study.series.get(
            slot="edema"
        )  # unique per study, not per series
        final, second = run(content, target=other_series)

        assert (first, final) == ("ready", "rejected")
        assert second.reject_reason == "duplicate_instance"
        assert Instance.objects.filter(status="ready").count() == 1

    # BT2.53
    def test_same_uid_in_another_study_is_accepted(self, run, patient, tech):
        content = makeDicomBytes(patient_id=patient.mrn)
        other = makeStudy(patient, tech[0])
        run(content)
        final, _ = run(content, target=other.series.get(slot="stroke"))

        assert final == "ready"

    # BT2.54
    def test_deleted_instance_frees_its_uid(self, run, patient):
        content = makeDicomBytes(patient_id=patient.mrn)
        _, first = run(content)
        Instance.objects.filter(pk=first.pk).update(deleted_at=timezone.now())

        final, _ = run(content)

        assert final == "ready"

    # BT2.55
    def test_patient_match_can_be_switched_off(self, run, settings):
        settings.DICOM_REQUIRE_PATIENT_MATCH = False

        final, instance = run(makeDicomBytes(patient_id="SOMEONE-ELSE"))

        assert final == "ready" and instance.reject_reason is None


@pytest.mark.django_db
class TestIdempotencyAndErrors:
    # BT2.57
    def test_rerun_is_a_noop(self, run, patient):
        _, instance = run(makeDicomBytes(patient_id=patient.mrn))
        before = (instance.dicom_key, instance.thumb_key, instance.updated_at)

        assert processInstanceNow(instance.pk) is None
        instance.refresh_from_db()
        assert (instance.dicom_key, instance.thumb_key, instance.updated_at) == before

    # BT2.58
    def test_rerun_on_rejected_stays_rejected(self, run):
        _, instance = run(makeFakeDicomBytes())

        assert processInstanceNow(instance.pk) is None
        instance.refresh_from_db()
        assert instance.status == "rejected"

    # BT2.59
    def test_unknown_instance_id_returns_none(self, db):
        assert processInstanceNow(uuid.uuid4()) is None

    # BT2.60
    def test_missing_stored_file_raises_oserror_and_stays_processing(
        self, series, tech
    ):
        instance, _, _ = storeUploadedInstance(
            series, SimpleUploadedFile("x.dcm", makeDicomBytes()), tech[0]
        )
        default_storage.delete(instance.dicom_key)

        with pytest.raises(OSError):
            processInstanceNow(instance.pk)
        instance.refresh_from_db()
        assert instance.status == "processing"

    # BT2.61
    def test_task_marks_render_failed_when_storage_keeps_failing(self, series, tech):
        instance, _, _ = storeUploadedInstance(
            series, SimpleUploadedFile("x.dcm", makeDicomBytes()), tech[0]
        )

        with mock.patch(
            "services.imaging_services.processInstanceNow", side_effect=OSError("disk")
        ):
            processInstance.apply(args=[str(instance.pk)], retries=1)  # the last try

        instance.refresh_from_db()
        assert (instance.status, instance.reject_reason) == (
            "rejected",
            "render_failed",
        )

    # BT2.62
    def test_logs_carry_no_header_values_or_names(self, run, patient, caplog):
        with caplog.at_level(logging.DEBUG):
            run(makeDicomBytes(patient_id=patient.mrn))
            run(makeDicomBytes(patient_id="OTHER-MRN"))

        assert NAME_MARKER not in caplog.text
        assert patient.mrn not in caplog.text
        assert "ignored.dcm" not in caplog.text
