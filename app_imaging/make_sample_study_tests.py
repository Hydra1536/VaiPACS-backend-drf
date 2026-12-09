import io
import uuid
from collections import Counter
from types import SimpleNamespace

import pydicom
import pytest
from django.core.management import CommandError, call_command
from pydicom.uid import ExplicitVRLittleEndian

from app_imaging.enums import PROCEDURE_EXTRA_SERIES, PROCEDURE_SERIES
from app_imaging.test_utils import makeInstance, makeSeries
from app_imaging.utils import createStudyForOrder, hasDicomMagic, readSeriesHeader
from app_ris.enums import ProcedureEnum
from app_ris.models import Patient
from app_ris.test_utils import makeOrder
from services.imaging_services import readDicomHeader, renderThumbnail

STROKE = ProcedureEnum.MRI_BRAIN_STROKE.value
LABELS = [label for _, label in PROCEDURE_SERIES[STROKE]]
EXTRAS = PROCEDURE_EXTRA_SERIES[STROKE]
FILE_COUNT = len(LABELS) * 5 + len(EXTRAS) * 3  # 6 x 5 + 8 x 3 = 54


@pytest.fixture
def orders(settings, tech, patient):
    settings.DEBUG = True
    user = tech[0]
    # sorts first but already has an image: must be skipped
    imaged = makeOrder(patient, user, accession_number="ACC-AAA-1", procedure=STROKE)
    makeInstance(makeSeries(createStudyForOrder(imaged)), user)
    target = makeOrder(patient, user, accession_number="ACC-BBB-1", procedure=STROKE)
    createStudyForOrder(target)
    return SimpleNamespace(imaged=imaged, target=target)


def readAll(folder):
    return [pydicom.dcmread(path) for path in sorted(folder.glob("*.dcm"))]


def test_writes_the_expected_series_plus_extras_for_the_scheduled_order(
    orders, tmp_path
):
    out = tmp_path / "sample-study"
    call_command("make_sample_study", "--out", str(out), stdout=io.StringIO())

    datasets = readAll(out)
    per_series = Counter(ds.SeriesDescription for ds in datasets)
    # the full protocol: 10-15 series, expected first (5 slices), then optional (3)
    assert list(per_series) == [*LABELS, *EXTRAS]
    assert 10 <= len(per_series) <= 15
    assert len(datasets) == FILE_COUNT
    assert len({ds.SeriesInstanceUID for ds in datasets}) == len(per_series)
    assert len({ds.SeriesNumber for ds in datasets}) == len(per_series)
    assert len({ds.SOPInstanceUID for ds in datasets}) == len(datasets)
    assert len({ds.StudyInstanceUID for ds in datasets}) == 1
    patient = orders.target.patient
    for ds in datasets:
        assert ds.PatientID == patient.mrn
        assert ds.AccessionNumber == orders.target.accession_number
        assert "PatientBirthDate" not in ds  # DOB never goes into sample files
        assert ds.file_meta.TransferSyntaxUID == ExplicitVRLittleEndian
        assert (ds.Modality, ds.Rows, ds.Columns) == ("MR", 256, 256)
        assert (ds.BitsAllocated, ds.PhotometricInterpretation) == (16, "MONOCHROME2")
        assert ds.PixelSpacing and ds.ImagePositionPatient and ds.SliceThickness
        assert ds.WindowCenter and ds.WindowWidth


def test_files_pass_the_upload_and_processing_checks(orders, tmp_path):
    out = tmp_path / "sample-study"
    call_command("make_sample_study", "--out", str(out), stdout=io.StringIO())
    study = orders.target.study
    instance = SimpleNamespace(pk=uuid.uuid4(), study_id=study.pk, study=study)

    for path in sorted(out.glob("*.dcm")):
        with path.open("rb") as handle:
            assert hasDicomMagic(handle)
            assert readSeriesHeader(handle) is not None
            raw = handle.read()
        dataset = readDicomHeader(raw, instance)  # raises InstanceRejectedError
        assert renderThumbnail(dataset)


def test_order_flag_and_unmatched_folder(orders, tmp_path):
    out = tmp_path / "sample-study"
    call_command(
        "make_sample_study",
        "--out",
        str(out),
        "--order",
        "ACC-AAA-1",
        "--unmatched",
        stdout=io.StringIO(),
    )
    assert {ds.AccessionNumber for ds in readAll(out)} == {"ACC-AAA-1"}
    unmatched = readAll(tmp_path / "sample-unmatched")
    assert len(unmatched) == FILE_COUNT
    assert {ds.AccessionNumber for ds in unmatched}.isdisjoint(
        {"ACC-AAA-1", "ACC-BBB-1"}
    )
    mrns = {ds.PatientID for ds in unmatched}
    assert len(mrns) == 1 and not Patient.objects.filter(mrn__in=mrns).exists()


def test_rerun_replaces_its_own_files(orders, tmp_path):
    out = tmp_path / "sample-study"
    for _ in range(2):
        call_command("make_sample_study", "--out", str(out), stdout=io.StringIO())
    assert len(list(out.glob("*.dcm"))) == FILE_COUNT


@pytest.mark.parametrize(
    "args,debug",
    [(["--order", "NOPE-1"], True), ([], False)],
)
def test_refuses_unknown_order_and_non_debug(orders, settings, tmp_path, args, debug):
    settings.DEBUG = debug
    settings.ALLOW_DEMO_SEED = False
    with pytest.raises(CommandError):
        call_command("make_sample_study", "--out", str(tmp_path / "x"), *args)
