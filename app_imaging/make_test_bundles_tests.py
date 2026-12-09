"""make_test_bundles (DEBUG only): the 01..05 import bundles for the two reserved
test orders (fixed MRN and accession, ensureTestBundleOrders). Synthetic phantom data
only; mirrors make_sample_study_tests.py. (updated 2026-12-06)"""

import io
import zipfile

import pydicom
import pytest
from django.core.management import CommandError, call_command

from app_imaging.management.commands.make_test_bundles import (
    BUNDLE_ORDERS,
    CINE_FRAMES,
    FLAIR_LABEL,
    FOLDER_SLICES,
    MISMATCH_PATIENT_ID,
    OWNED,
    T1_LABEL,
    UNKNOWN_ACCESSION,
    ZIP_SLICES,
    ensureTestBundleOrders,
)
from app_imaging.test_utils import makeInstance, makeSeries
from app_ris.enums import OrderStatusEnum
from app_ris.models import AccessionCounter, Order, Patient
from app_ris.test_utils import makePatient, makeStaff

MRN1, MRN2 = BUNDLE_ORDERS[0][0], BUNDLE_ORDERS[1][0]
ACC1, ACC2 = BUNDLE_ORDERS[0][-1], BUNDLE_ORDERS[1][-1]


@pytest.fixture
def desk(settings, db):
    settings.DEBUG = True
    return makeStaff("Front desk", email="desk@g.com")[0]


def runCommand(out, frontend=None):
    """Never the real workspace folders: --out always, and a tmp mirror or none."""
    mirror = ["--frontend-out", str(frontend)] if frontend else ["--no-frontend"]
    output = io.StringIO()
    call_command("make_test_bundles", "--out", str(out), *mirror, stdout=output)
    return output.getvalue()


def readAll(folder):
    return [pydicom.dcmread(path) for path in sorted(folder.rglob("*.dcm"))]


def readBytes(folder):
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_writes_the_01_to_05_layout_and_readme_with_the_fixed_orders(desk, tmp_path):
    runCommand(tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(OWNED)
    assert [p.name for p in (tmp_path / "01-single").iterdir()] == ["single.dcm"]
    assert (tmp_path / "03-zip" / "study.zip").is_file()
    assert (tmp_path / "04-multiframe" / "cine-8frames.dcm").is_file()
    assert sorted(p.name for p in (tmp_path / "05-edge").iterdir()) == [
        "duplicate-of-single.dcm",
        "mrn-mismatch.dcm",
        "unknown-accession.dcm",
    ]
    readme = (tmp_path / "README.txt").read_text(encoding="utf-8")
    for expected in (ACC1, ACC2, MRN1, MRN2, UNKNOWN_ACCESSION):
        assert expected in readme
    assert "PatientBirthDate" not in readme
    assert "prepare-test-bundles" not in readme
    assert "reset_demo_data --yes" in readme and "seed_all" in readme


def test_no_birth_date_in_any_file(desk, tmp_path):
    runCommand(tmp_path)

    for _, _, _, _, birth_date, _ in BUNDLE_ORDERS:
        for content in readBytes(tmp_path).values():
            assert f"{birth_date:%Y%m%d}".encode() not in content
    for ds in readAll(tmp_path):
        assert "PatientBirthDate" not in ds


def test_folder_bundle_is_one_study_of_two_tagged_series(desk, tmp_path):
    runCommand(tmp_path)

    datasets = readAll(tmp_path / "02-multi-series-folder")
    assert len(datasets) == 2 * FOLDER_SLICES
    assert {ds.SeriesDescription for ds in datasets} == {T1_LABEL, FLAIR_LABEL}
    assert len({ds.SeriesInstanceUID for ds in datasets}) == 2
    assert len({ds.StudyInstanceUID for ds in datasets}) == 1
    assert len({ds.SOPInstanceUID for ds in datasets}) == len(datasets)
    for ds in datasets:
        assert ds.PatientID == MRN1
        assert ds.AccessionNumber == ACC1
        assert ds.SOPInstanceUID == ds.file_meta.MediaStorageSOPInstanceUID


def test_zip_has_nested_dicom_files_and_the_junk_entries(desk, tmp_path):
    runCommand(tmp_path)

    with zipfile.ZipFile(tmp_path / "03-zip" / "study.zip") as archive:
        names = archive.namelist()
        assert "case/DICOMDIR" in names
        assert "case/.DS_Store" in names
        assert "case/readme.txt" in names
        assert any(name.startswith("__MACOSX/") for name in names)
        dicom = [n for n in names if n.endswith(".dcm") and "__MACOSX" not in n]
        assert len(dicom) == 2 * ZIP_SLICES
        assert all(name.startswith("case/study/series-") for name in dicom)
        datasets = [pydicom.dcmread(io.BytesIO(archive.read(name))) for name in dicom]
    for ds in datasets:  # patient 2
        assert ds.PatientID == MRN2
        assert ds.AccessionNumber == ACC2


def test_cine_is_an_uncompressed_8_frame_file(desk, tmp_path):
    runCommand(tmp_path)

    ds = pydicom.dcmread(tmp_path / "04-multiframe" / "cine-8frames.dcm")
    assert CINE_FRAMES == 8 and int(ds.NumberOfFrames) == 8
    assert ds.file_meta.TransferSyntaxUID.is_little_endian
    assert not ds.file_meta.TransferSyntaxUID.is_compressed
    assert ds.pixel_array.shape == (8, ds.Rows, ds.Columns)
    assert ds.AccessionNumber == ACC1


def test_edge_files(desk, tmp_path):
    runCommand(tmp_path)

    single = pydicom.dcmread(tmp_path / "01-single" / "single.dcm")
    edge = tmp_path / "05-edge"
    duplicate = pydicom.dcmread(edge / "duplicate-of-single.dcm")
    mismatch = pydicom.dcmread(edge / "mrn-mismatch.dcm")
    unknown = pydicom.dcmread(edge / "unknown-accession.dcm")

    assert duplicate.SOPInstanceUID == single.SOPInstanceUID
    assert mismatch.AccessionNumber == ACC1
    assert mismatch.PatientID == MISMATCH_PATIENT_ID != MRN1
    assert unknown.AccessionNumber == UNKNOWN_ACCESSION
    assert unknown.StudyInstanceUID != single.StudyInstanceUID
    assert not Order.objects.filter(accession_number=UNKNOWN_ACCESSION).exists()
    every_sop = [ds.SOPInstanceUID for ds in readAll(tmp_path)]
    assert len(set(every_sop)) == len(every_sop) - 1  # only the duplicate repeats


def test_rerun_writes_byte_identical_files(desk, tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    runCommand(first)
    runCommand(second)

    first_files = readBytes(first)
    assert first_files == readBytes(second)
    assert len(first_files) == 1 + 2 * FOLDER_SLICES + 1 + 1 + 3 + 1  # + zip, README


def test_rerun_replaces_its_own_files_and_keeps_foreign_ones(desk, tmp_path):
    runCommand(tmp_path)
    before = readBytes(tmp_path)
    (tmp_path / "mine.txt").write_text("keep", encoding="utf-8")

    runCommand(tmp_path)

    assert (tmp_path / "mine.txt").read_text(encoding="utf-8") == "keep"
    after = readBytes(tmp_path)
    after.pop("mine.txt")
    assert after == before


def test_frontend_mirror_gets_the_same_files_and_keeps_foreign_ones(desk, tmp_path):
    out, mirror = tmp_path / "docs", tmp_path / "frontend" / "test-bundles"
    mirror.mkdir(parents=True)
    (mirror / "keep.txt").write_text("keep", encoding="utf-8")

    runCommand(out, frontend=mirror)

    copied = readBytes(mirror)
    assert copied.pop("keep.txt") == b"keep"
    assert copied == readBytes(out)


def test_no_frontend_and_a_missing_frontend_folder_skip_the_mirror(desk, tmp_path):
    mirror = tmp_path / "frontend" / "test-bundles"

    runCommand(tmp_path / "a")  # --no-frontend
    output = runCommand(tmp_path / "b", frontend=mirror)  # tmp_path/frontend missing

    assert not (tmp_path / "frontend").exists()
    assert "frontend copy skipped" in output
    assert (tmp_path / "b" / "README.txt").is_file()


def test_helper_is_idempotent_and_never_uses_the_accession_counter(desk):
    first = ensureTestBundleOrders()
    second = ensureTestBundleOrders()

    assert [o.pk for o in first] == [o.pk for o in second]
    assert [o.accession_number for o in first] == [ACC1, ACC2]
    assert [o.patient.mrn for o in first] == [MRN1, MRN2]
    assert Patient.objects.count() == 2 and Order.objects.count() == 2
    for order in first:
        assert order.status == OrderStatusEnum.SCHEDULED.value
        assert order.created_by == desk
        assert order.study is not None  # the order_created receiver ran
    assert not AccessionCounter.objects.exists()  # no clash with ACC-YYYYMMDD-NNNN


def test_order_with_images_is_left_untouched(desk, tmp_path):
    order = ensureTestBundleOrders()[0]
    makeInstance(makeSeries(order.study), desk)
    order.refresh_from_db()
    before = (order.status, order.version, order.updated_at, order.patient_id)
    out = tmp_path / "out"  # tmp_path also holds MEDIA_ROOT (conftest)

    output = runCommand(out)

    order.refresh_from_db()
    assert (order.status, order.version, order.updated_at, order.patient_id) == before
    assert order.study.instances.count() == 1
    assert Order.objects.count() == 2
    assert f"{ACC1} already has images" in output
    assert ACC1 in (out / "README.txt").read_text(encoding="utf-8")


def test_without_seeded_staff_is_a_clear_error_before_any_write(settings, db, tmp_path):
    settings.DEBUG = True
    makeStaff("Front desk")  # not a seed_demo email
    out = tmp_path / "out"

    with pytest.raises(CommandError, match="seed_clinical_roles"):
        runCommand(out)
    assert not out.exists()
    assert not Order.objects.exists()


def test_reserved_mrn_on_a_foreign_patient_is_refused(desk, tmp_path):
    other = makeStaff("Front desk")[0]
    makePatient(other, mrn=MRN1)

    with pytest.raises(CommandError, match="did not create"):
        runCommand(tmp_path / "out")
    assert not Order.objects.exists()
    assert not (tmp_path / "out").exists()


def test_refused_with_debug_and_allow_off(desk, settings, tmp_path):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = False

    with pytest.raises(CommandError, match="APP_DEBUG"):
        runCommand(tmp_path / "c")
    assert not Order.objects.exists()
