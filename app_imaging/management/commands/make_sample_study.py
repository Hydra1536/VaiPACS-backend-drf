import secrets
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from app_imaging.enums import PROCEDURE_EXTRA_SERIES, PROCEDURE_SERIES
from app_imaging.models import Instance
from app_imaging.synthetic import phantom
from app_ris.enums import PROCEDURE_LABELS, OrderStatusEnum, ProcedureEnum
from app_ris.models import Order, Patient
from utils_common.seed_utils import assertSeedAllowed

STROKE = ProcedureEnum.MRI_BRAIN_STROKE.value
EXPECTED_SLICES = 5
EXTRA_SLICES = 3  # the protocol's optional series: imported, left untagged
UNMATCHED_NAME = "SYNTHETIC^UNMATCHED"
FILE_GLOB = "SE*_IM*.dcm"  # this command's own files; the only ones it replaces


def writeStudy(out, fields) -> tuple[int, int]:
    """The full protocol: its expected series (named by their slot label, so the
    import tags them) plus its optional ones (PROCEDURE_EXTRA_SERIES), one flat
    folder of SE<nn>_IM<nnnn>.dcm. Returns (series, files)."""
    plan = [(label, EXPECTED_SLICES) for _, label in PROCEDURE_SERIES[STROKE]]
    plan += [(label, EXTRA_SLICES) for label in PROCEDURE_EXTRA_SERIES[STROKE]]
    return phantom.writeStudy(out, fields, plan, FILE_GLOB)


def studyFields(mrn, name, sex, accession) -> dict:
    return phantom.studyFields(
        mrn,
        name,
        sex,
        accession,
        timezone.localdate().strftime("%Y%m%d"),
        PROCEDURE_LABELS[STROKE],
    )


def unusedValue(prefix, model, field) -> str:
    for _ in range(20):
        value = f"{prefix}{secrets.randbelow(10**6):06d}"
        if not model.objects.filter(**{field: value}).exists():
            return value
    raise CommandError(f"No unused {field} found; try again.")


class Command(BaseCommand):
    help = (
        "Demo seed (APP_DEBUG=True or ALLOW_DEMO_SEED=true): write one synthetic stroke-protocol MR study as "
        "DICOM files for a seeded scheduled order without images: the full protocol, "
        "6 expected + 8 optional series. --unmatched also writes sample-unmatched/ with an unknown "
        "accession and MRN. Synthetic phantom pixels only; no date of birth."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--out",
            help="Folder (default docs/samples/sample-study); its SE*_IM*.dcm are replaced",
        )
        parser.add_argument("--order", help="Accession of the target order")
        parser.add_argument("--unmatched", action="store_true")

    def handle(self, *args, **options):
        assertSeedAllowed("make_sample_study")
        out = Path(
            options["out"]
            or Path(settings.BASE_DIR).parent / "docs" / "samples" / "sample-study"
        )
        order = self.getOrder(options["order"])
        patient = order.patient
        fields = studyFields(
            patient.mrn,
            f"{patient.last_name}^{patient.first_name}",
            patient.sex,
            order.accession_number,
        )
        series, files = writeStudy(out, fields)
        self.stdout.write(
            f"{out}: {series} series, {files} files for accession "
            f"{order.accession_number} (MRN {patient.mrn})."
        )
        self.stdout.write(
            "  Import against that order: the files match it by accession and MRN; "
            "the 6 expected series are tagged automatically, the optional ones stay "
            "untagged."
        )

        if options["unmatched"]:
            unmatched = out.parent / "sample-unmatched"
            accession = unusedValue("SYNUNM", Order, "accession_number")
            mrn = unusedValue("SYNMRN", Patient, "mrn")
            series, files = writeStudy(
                unmatched, studyFields(mrn, UNMATCHED_NAME, "O", accession)
            )
            self.stdout.write(
                f"{unmatched}: {series} series, {files} files, accession {accession} "
                f"(MRN {mrn}) matches no order."
            )
            self.stdout.write(
                "  Import it to test the Mismatch flow: it lands in the unmatched list."
            )
        self.stdout.write(self.style.SUCCESS("Synthetic sample study written."))

    def getOrder(self, accession):
        orders = Order.objects.select_related("patient")
        if accession:
            order = orders.filter(accession_number=accession).first()
            if order is None:
                raise CommandError(f"No order with accession {accession}.")
            if order.procedure != STROKE:
                raise CommandError("Only stroke-protocol orders are supported.")
            return order
        order = (
            orders.filter(
                status=OrderStatusEnum.SCHEDULED.value,
                procedure=STROKE,
                patient__deleted_at__isnull=True,
            )
            .exclude(
                Exists(
                    Instance.objects.filter(
                        study__order=OuterRef("pk"), deleted_at__isnull=True
                    )
                )
            )
            .order_by("accession_number")
            .first()
        )
        if order is None:
            raise CommandError(
                "No scheduled stroke-protocol order without images: run "
                "`python manage.py seed_demo` or pass --order <accession>."
            )
        return order
