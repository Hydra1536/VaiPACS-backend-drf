import shutil
import zipfile
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from pydicom.uid import generate_uid

from app_auth.models import User
from app_imaging.enums import PROCEDURE_SERIES, SeriesSlotEnum
from app_imaging.models import Instance
from app_imaging.synthetic import datasetToBytes
from app_imaging.synthetic.phantom import (
    makeDataset,
    makePixels,
    makeSeries,
    studyFields,
)
from app_ris.enums import PROCEDURE_LABELS, PriorityEnum, ProcedureEnum, SexEnum
from app_ris.models import Order, Patient
from app_ris.utils import createOrder
from utils_common.seed_utils import assertSeedAllowed

STROKE = ProcedureEnum.MRI_BRAIN_STROKE.value
# (updated 2026-12-06) the two reserved test-bundle orders: synthetic, fixed, so the
# committed bundle files always match. "ACC-BUNDLE-" never comes from the
# ACC-YYYYMMDD-NNNN counter; the MRNs are outside the seed_demo range (2000000-2999999).
# (MRN, last name, first name, sex, birth date, accession)
BUNDLE_ORDERS = [
    ("9000001", "BUNDLE", "Alpha", SexEnum.FEMALE.value, date(1961, 4, 12), "ACC-BUNDLE-0001"),
    ("9000002", "BUNDLE", "Beta", SexEnum.MALE.value, date(1979, 9, 3), "ACC-BUNDLE-0002"),
]  # fmt: skip
BUNDLE_STAFF = ("desk@g.com", "tech@g.com")  # the seed_demo users, first found wins
BUNDLE_INDICATION = "Synthetic import test order (DICOM test bundles)"
BUNDLE_PHYSICIAN = "Dr. Test Bundle (Synthetic)"
STUDY_DATE = "20261201"  # fixed: the files are the same on every run
ZIP_DATE_TIME = (2026, 12, 1, 9, 0, 0)
# expected series labels ("AX T1 basic", "AX T2 Flair"): the import auto-tags them
T1_LABEL = dict(PROCEDURE_SERIES[STROKE])[SeriesSlotEnum.COMPARISON.value]
FLAIR_LABEL = dict(PROCEDURE_SERIES[STROKE])[SeriesSlotEnum.EDEMA.value]
FOLDER_SLICES = 5
ZIP_SLICES = 3
CINE_FRAMES = 8
MISMATCH_PATIENT_ID = "SYN-MISMATCH-01"
UNKNOWN_ACCESSION = "SYN-NOORDER-01"
# the only names this command writes (and wipes) inside --out and --frontend-out
OWNED = [
    "01-single",
    "02-multi-series-folder",
    "03-zip",
    "04-multiframe",
    "05-edge",
    "README.txt",
]
README = """Synthetic DICOM test bundles (phantom pixels, no real patient, no birth date).
Written by: python manage.py make_test_bundles (backend). The files never change: they
belong to the two reserved test orders that seed_all creates (updated 2026-12-06).

Patient 1: {name1}, MRN {mrn1}, accession {acc1}.
Patient 2: {name2}, MRN {mrn2}, accession {acc2}.

01-single/single.dcm
    Import -> matched to {acc1} (series "Single test image", untagged).
02-multi-series-folder/ (pick the folder)
    10 files, one study, 2 series -> matched to {acc1}; the series are tagged
    "{t1}" and "{flair}" automatically.
03-zip/study.zip
    Patient 2, nested folders, 6 DICOM files -> matched to {acc2}, 2 series tagged.
    DICOMDIR, .DS_Store and __MACOSX/ inside are skipped by the browser. readme.txt is NOT skipped: it shows as "Not imported: This isn't a DICOM Part 10 file" (expected, 1 red row).
04-multiframe/cine-8frames.dcm
    One file, NumberOfFrames 8, uncompressed -> matched to {acc1}; the viewer
    scrolls through 8 frames.
05-edge/duplicate-of-single.dcm
    The same SOPInstanceUID as 01 -> "Already imported" (stored nothing) once 01
    is in.
05-edge/mrn-mismatch.dcm
    Accession {acc1} with another PatientID -> Mismatch worklist, patient_mismatch.
05-edge/unknown-accession.dcm
    Accession {unknown} (no such order) -> Mismatch worklist, no_order.

HOW TO TEST (updated 2026-12-06)
Import any time: nothing to reset or regenerate first. An order that already has
images answers "Already imported" for every file it already has and adds what is new;
a completed study sends new files to Mismatch (order_closed).
To test from scratch (dev only): python manage.py reset_demo_data --yes, then
python manage.py seed_all; it recreates the two reserved orders with no images.
Run granian, Celery worker and Memurai; Celery processes each image.
1. Sign in as a Front desk or Technologist user (e.g. desk@g.com or tech@g.com; Admin
   cannot import). Header -> "Import images".
2. Import in this order and check each result:
   - 01-single/single.dcm: 1 imported, order {acc1} gets an untagged series.
   - 05-edge/duplicate-of-single.dcm: "Already imported", nothing stored.
   - 02-multi-series-folder: pick the folder; 10 imported, 2 series tagged.
   - 04-multiframe/cine-8frames.dcm: 1 imported; open the study, the viewer scrolls 8 frames.
   - 03-zip/study.zip: 6 imported on {acc2}, 2 series tagged; junk files are skipped.
   - 05-edge/mrn-mismatch.dcm and 05-edge/unknown-accession.dcm: 2 rows appear in
     Mismatch (patient_mismatch and no_order). Attach the first to the right order, discard
     the second (discard needs the Admin user).
3. To run it all again from scratch: reset_demo_data --yes, then seed_all, then repeat
   from step 1.
"""


def ensureTestBundleOrders() -> list[Order]:
    """The two reserved test-bundle orders (fixed MRN and accession), created once by
    a seed_demo staff user. An existing order is returned as it is, images or not.
    Called by make_test_bundles and seed_all only (updated 2026-12-06)."""
    staff = User.objects.filter(email__in=BUNDLE_STAFF).order_by("email").first()
    if staff is None:
        raise CommandError(
            "No desk@g.com or tech@g.com user: run seed_clinical_roles and seed_demo "
            "(or seed_all) first."
        )
    orders = []
    with transaction.atomic():
        for mrn, last_name, first_name, sex, birth_date, accession in BUNDLE_ORDERS:
            patient, _ = Patient.objects.select_related("created_by").get_or_create(
                mrn=mrn,
                defaults={
                    "last_name": last_name,
                    "first_name": first_name,
                    "sex": sex,
                    "birth_date": birth_date,
                    "created_by": staff,
                },
            )
            # synthetic data must never land on a real record that shares the MRN
            if patient.created_by.email not in BUNDLE_STAFF:
                raise CommandError(
                    f"MRN {mrn} belongs to a patient the demo seed did not create: "
                    "refusing to add a test order. Nothing was changed."
                )
            order = (
                Order.objects.select_related("patient")
                .filter(accession_number=accession)
                .first()
            )
            if order is None:
                order = createOrder(
                    patient=patient,
                    priority=PriorityEnum.ROUTINE.value,
                    clinical_indication=BUNDLE_INDICATION,
                    referring_physician=BUNDLE_PHYSICIAN,
                    created_by=staff,
                    procedure=STROKE,
                    accession_number=accession,
                )
            elif order.patient_id != patient.pk:
                raise CommandError(
                    f"Accession {accession} belongs to another patient: refusing. "
                    "Nothing was changed."
                )
            orders.append(order)
    return orders


def fixedUid(*parts) -> str:
    """The same UID on every run for the same parts: the bundles are committed."""
    return generate_uid(entropy_srcs=[str(part) for part in parts])


def bundleSeries(fields, number, label) -> dict:
    uid = fixedUid(fields["AccessionNumber"], "series", number)
    return {**makeSeries(number, label), "SeriesInstanceUID": uid}


def bundleSlice(fields, series, index):
    ds = makeDataset(fields, series, index)
    uid = fixedUid(series["SeriesInstanceUID"], index)
    ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = uid
    return ds


def zipEntry(name, compress_type=zipfile.ZIP_DEFLATED) -> zipfile.ZipInfo:
    """A fixed timestamp (writestr(name) stamps the current time)."""
    info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
    info.compress_type = compress_type
    info.external_attr = 0o600 << 16  # what writestr(name) sets
    return info


def writeDataset(path: Path, ds):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(datasetToBytes(ds))


def makeCine(fields, series, frames):
    """One uncompressed multi-frame dataset: `frames` phantom slices."""
    ds = bundleSlice(fields, series, 0)
    ds.NumberOfFrames = frames
    ds.PixelData = b"".join(
        makePixels(series["SeriesNumber"], index).tobytes() for index in range(frames)
    )
    return ds


def wipeOwned(folder: Path):
    for name in OWNED:
        path = folder / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


class Command(BaseCommand):
    help = (
        "Demo seed (APP_DEBUG=True or ALLOW_DEMO_SEED=true): write the synthetic DICOM "
        "import test bundles (single file, multi-series folder, ZIP, multi-frame, edge "
        "cases) for the two reserved test orders (created once if missing). Same "
        "bytes on every run; mirrored to the frontend repo's test-bundles folder."
    )

    def add_arguments(self, parser):
        workspace = Path(settings.BASE_DIR).parent
        parser.add_argument(
            "--out",
            default=str(workspace / "docs" / "samples" / "test-bundles"),
            help="Folder (default docs/samples/test-bundles in the workspace)",
        )
        parser.add_argument(
            "--frontend-out",
            default=str(workspace / "frontend" / "test-bundles"),
            help="Mirror folder (default frontend/test-bundles; skipped when the "
            "frontend folder does not exist)",
        )
        parser.add_argument(
            "--no-frontend", action="store_true", help="Do not write the mirror"
        )

    def handle(self, *args, **options):
        assertSeedAllowed("make_test_bundles")
        order1, order2 = ensureTestBundleOrders()
        out = Path(options["out"])
        mirror = None if options["no_frontend"] else Path(options["frontend_out"])
        if mirror is not None and not mirror.parent.is_dir():
            self.stdout.write(f"{mirror.parent} not found: frontend copy skipped.")
            mirror = None

        wipeOwned(out)
        out.mkdir(parents=True, exist_ok=True)
        fields1, fields2 = self.getFields(order1), self.getFields(order2)
        self.writeBundles(out, fields1, fields2)
        (out / "README.txt").write_text(
            README.format(
                name1=fields1["PatientName"],
                mrn1=order1.patient.mrn,
                acc1=order1.accession_number,
                name2=fields2["PatientName"],
                mrn2=order2.patient.mrn,
                acc2=order2.accession_number,
                t1=T1_LABEL,
                flair=FLAIR_LABEL,
                unknown=UNKNOWN_ACCESSION,
            ),
            encoding="utf-8",
        )
        if mirror is not None:
            wipeOwned(mirror)
            mirror.mkdir(exist_ok=True)
            for name in OWNED:
                if (out / name).is_dir():
                    shutil.copytree(out / name, mirror / name)
                else:
                    shutil.copyfile(out / name, mirror / name)
            self.stdout.write(f"Copied to {mirror}.")

        for order in (order1, order2):
            if Instance.objects.filter(
                study__order=order, deleted_at__isnull=True
            ).exists():
                self.stdout.write(
                    f"{order.accession_number} already has images: importing again "
                    "answers duplicate for what it has."
                )
        self.stdout.write(
            f"{out}: patient 1 {order1.accession_number}, "
            f"patient 2 {order2.accession_number}; see README.txt."
        )
        self.stdout.write(self.style.SUCCESS("Synthetic test bundles written."))

    def getFields(self, order):
        patient = order.patient
        accession = order.accession_number
        return {
            **studyFields(
                patient.mrn,
                f"{patient.last_name}^{patient.first_name}",
                patient.sex,
                accession,
                STUDY_DATE,
                PROCEDURE_LABELS[STROKE],
            ),
            "StudyInstanceUID": fixedUid(accession, "study"),
            "FrameOfReferenceUID": fixedUid(accession, "frame"),
        }

    def writeBundles(self, out, fields1, fields2):
        single = bundleSlice(fields1, bundleSeries(fields1, 3, "Single test image"), 0)
        writeDataset(out / "01-single" / "single.dcm", single)

        folder = out / "02-multi-series-folder"
        for number, label in enumerate((T1_LABEL, FLAIR_LABEL), start=1):
            series = bundleSeries(fields1, number, label)
            for index in range(FOLDER_SLICES):
                ds = bundleSlice(fields1, series, index)
                writeDataset(folder / label / f"IM{index + 1:04d}.dcm", ds)

        self.writeZip(out / "03-zip" / "study.zip", fields2)

        cine_series = bundleSeries(fields1, 4, "Cine 8 frames")
        cine = makeCine(fields1, cine_series, CINE_FRAMES)
        writeDataset(out / "04-multiframe" / "cine-8frames.dcm", cine)

        edge = out / "05-edge"
        writeDataset(edge / "duplicate-of-single.dcm", single)  # same SOP as 01
        mismatch = {**fields1, "PatientID": MISMATCH_PATIENT_ID}
        mismatch_series = bundleSeries(mismatch, 5, "Mismatch test")
        writeDataset(
            edge / "mrn-mismatch.dcm", bundleSlice(mismatch, mismatch_series, 0)
        )
        unknown = {
            **fields1,
            "AccessionNumber": UNKNOWN_ACCESSION,
            "StudyInstanceUID": fixedUid(UNKNOWN_ACCESSION, "study"),
        }
        unknown_series = bundleSeries(unknown, 6, "No order test")
        writeDataset(
            edge / "unknown-accession.dcm", bundleSlice(unknown, unknown_series, 0)
        )

    def writeZip(self, path: Path, fields):
        """Nested folders plus the junk a real export carries (skipped by the app)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            for number, label in enumerate((T1_LABEL, FLAIR_LABEL), start=1):
                series = bundleSeries(fields, number, label)
                folder = f"case/study/series-{number:02d}"
                for index in range(ZIP_SLICES):
                    name = f"IM{index + 1:04d}.dcm"
                    ds = bundleSlice(fields, series, index)
                    archive.writestr(zipEntry(f"{folder}/{name}"), datasetToBytes(ds))
                    archive.writestr(
                        zipEntry(f"__MACOSX/{folder}/._{name}"),
                        b"\x00\x05\x16\x07 synthetic AppleDouble",
                    )
            archive.writestr(
                zipEntry("case/DICOMDIR"), b"synthetic DICOMDIR placeholder"
            )
            archive.writestr(
                zipEntry("case/.DS_Store"), b"\x00\x00\x00\x01Bud1 synthetic"
            )
            archive.writestr(
                zipEntry("case/readme.txt", zipfile.ZIP_STORED),
                "Synthetic test study (phantom images, not a real patient).\n",
            )
