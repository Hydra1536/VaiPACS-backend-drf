import copy
import random
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pydicom
from pydicom.uid import generate_uid
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from app_auth.models import User
from app_imaging.enums import (
    PROCEDURE_EXTRA_SERIES,
    PROCEDURE_SERIES,
    InstanceStatusEnum,
    UnmatchedReasonEnum,
)
from app_imaging.models import Instance, UnmatchedStudy
from app_imaging.synthetic import (
    SLOTS,
    buildStudy,
    corrupt,
    datasetToBytes,
    loadBrainModel,
)
from app_imaging.utils import (
    findPriorStudies,
    getExamDate,
    getOrCreateSeries,
    hasDicomMagic,
    hasReadyInstances,
    importInstance,
    lockStudy,
    readImportHeader,
    readSeriesHeader,
    setOrderStatus,
    storeUploadedInstance,
)
from app_ris.enums import OrderStatusEnum, PriorityEnum, ProcedureEnum
from app_ris.management.commands.seed_demo import (
    ORDER_COUNT,
    REFERRING_PHYSICIANS,
    getDemoMrns,
)
from app_ris.management.commands.seed_demo import SEED as BASE_SEED
from app_ris.models import Order
from app_ris.utils import createOrder
from services.imaging_services import processInstanceNow
from utils_common.seed_utils import assertSeedAllowed

# Synthetic demo images only (BrainWeb simulated anatomy, made-up patients).
SEED = 20261201
READY = "ready_for_read"
PARTIAL = "images_uploading"
REJECTS = "reject_samples"
PRIOR = "prior"
READY_COUNT = 5
PARTIAL_COUNT = 3
PRIOR_PATIENT_COUNT = 6
LINKED_PRIOR_MONTHS = (9, 18)  # the linked patient's two priors
PRIOR_SLICES = 8
# one per prior; also tells seeded priors apart from phase-1 orders (idempotency)
PRIOR_INDICATIONS = [
    "Follow-up of known infarct",
    "Headache, r/o mass",
    "Dizziness and imbalance; r/o posterior fossa lesion",
    "Follow-up of small vessel ischaemic change",
    "Transient right arm numbness, r/o TIA",
    "Memory complaints; baseline MRI brain",
    "Recurrent headaches with visual aura; r/o structural lesion",
]
REJECT_KINDS = ("wrong_patient", "burned_in", "jpeg2000_syntax", "multi_frame")
STAFF_LOGINS = [("tech@g.com", "Technologist"), ("rad@g.com", "Radiologist")]
# the Mismatch worklist samples (seedUnmatched): an accession no order has
UNMATCHED_SAMPLE_ACCESSION = "EXT-0000001"
UNMATCHED_SLICES = 4
STROKE = ProcedureEnum.MRI_BRAIN_STROKE.value
# optional series label -> the rendered stack (SeriesDescription) it is copied
# from, so the full protocol renders nothing more than the 6 slots
EXTRA_SOURCES = {
    "Localizer": "AX T1",
    "SAG T1": "SAG T1 POST",
    "COR T2": "COR T1 POST",
    "AX DWI b0": "AX T2",
    "ADC map": "AX ADC",
    "TOF MRA 3D": "AX T1 POST",
    "MRA MIP": "AX T1 POST",
    "AX T1 post-contrast": "AX T1 POST",
}


def toFullProtocol(datasets) -> tuple[dict, list]:
    """buildStudy's slots -> (the 6 expected series: each slot's first stack named
    by its label, the optional series: PROCEDURE_EXTRA_SERIES copied from the
    rendered stacks with new UIDs). 14 series, the stroke protocol in full."""
    stacks: dict = {}
    for slot_datasets in datasets.values():
        for ds in slot_datasets:
            stacks.setdefault(ds.SeriesDescription, []).append(ds)
    labels = dict(PROCEDURE_SERIES[STROKE])
    expected = {}
    for slot, slot_datasets in datasets.items():
        first = slot_datasets[0].SeriesInstanceUID
        expected[slot] = [ds for ds in slot_datasets if ds.SeriesInstanceUID == first]
        for ds in expected[slot]:
            ds.SeriesDescription = labels[slot]
    extras = []
    number = max(int(ds.SeriesNumber) for stack in stacks.values() for ds in stack)
    for label in PROCEDURE_EXTRA_SERIES[STROKE]:
        number += 1
        series_uid = generate_uid()
        for index, source in enumerate(stacks[EXTRA_SOURCES[label]], start=1):
            ds = copy.deepcopy(source)
            ds.SeriesInstanceUID, ds.SeriesNumber = series_uid, number
            ds.SeriesDescription, ds.InstanceNumber = label, index
            ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
            extras.append(ds)
    return expected, extras


def getDemoOrders() -> list:
    """The phase-1 orders: oldest ORDER_COUNT accessions of the demo patients."""
    return list(
        Order.objects.filter(patient__mrn__in=getDemoMrns(random.Random(BASE_SEED)))
        .exclude(clinical_indication__in=PRIOR_INDICATIONS)
        .select_related("patient")
        .order_by("accession_number")[:ORDER_COUNT]
    )


class Command(BaseCommand):
    help = (
        "Demo seed (APP_DEBUG=True or ALLOW_DEMO_SEED=true): synthetic MRI images on top of seed_demo - 5 "
        "ready-for-read studies, 3 partly uploaded, 1 with reject samples, and 7 "
        "older prior studies for 6 patients (one linked as comparison). Uses the real "
        "upload and processing code as tech@g.com. Idempotent: studies that already "
        "have images are skipped; never deletes anything. Then runs "
        "seed_demo_reading (annotations, reports, export selections)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--slices", type=int, default=8, help="1-64 per stack")
        parser.add_argument(
            "--limit-studies", type=int, help="Only the first N studies of the plan"
        )
        parser.add_argument(
            "--source",
            help="A make_synthetic_dicom folder; its files fill the first study only",
        )
        parser.add_argument("--no-priors", action="store_true")
        parser.add_argument(
            "--no-reading", action="store_true", help="Skip seed_demo_reading"
        )

    def handle(self, *args, **options):
        assertSeedAllowed("seed_demo_studies")
        slices, limit = options["slices"], options["limit_studies"]
        if not 1 <= slices <= 64:
            raise CommandError("--slices must be 1-64.")
        if limit is not None and limit < 1:
            raise CommandError("--limit-studies must be at least 1.")
        source = Path(options["source"]) if options["source"] else None
        if source is not None and not source.is_dir():
            raise CommandError(f"--source {source} is not a folder.")

        tech = User.objects.filter(email="tech@g.com").first()
        desk = User.objects.filter(email="desk@g.com").first()
        orders = getDemoOrders()
        if tech is None or desk is None or len(orders) < ORDER_COUNT:
            raise CommandError(
                "Phase-1 demo data not found: run `python manage.py seed_demo` first."
            )

        plan = self.getPlan(orders)
        if options["no_priors"]:
            plan = [item for item in plan if item["stage"] != PRIOR]
        plan = plan[:limit]
        # no runtime download outside dev: a missing model means the phantom
        model = loadBrainModel(
            settings.DEMO_MODEL_CACHE_DIR or None, allow_download=settings.DEBUG
        )
        self.stdout.write(f"Anatomy source: {model.source}. {len(plan)} studies.")
        for number, item in enumerate(plan, start=1):
            item_source = source if number == 1 else None
            self.seedStudy(
                item, number, len(plan), model, slices, item_source, desk, tech
            )
        if not options["no_priors"]:
            self.linkComparison(plan)
        self.printSummary(plan)
        self.seedUnmatched(model, tech)
        if not options["no_reading"]:
            call_command("seed_demo_reading", stdout=self.stdout)

    def getPlan(self, orders):
        """Every study this seed fills, in run order (deterministic per order list)."""
        rng = random.Random(SEED)
        orders_per_patient = Counter(order.patient_id for order in orders)
        active = [o for o in orders if o.status != OrderStatusEnum.CANCELLED.value]
        # a patient with one current order, so its newest prior is the seeded one
        linked = rng.choice(
            [o for o in active if orders_per_patient[o.patient_id] == 1]
        )
        picks = rng.sample(
            [o for o in active if o is not linked], READY_COUNT - 1 + PARTIAL_COUNT + 1
        )
        ready = [linked, *picks[: READY_COUNT - 1]]
        partial = picks[READY_COUNT - 1 : -1]
        rejects = picks[-1]

        picked = {order.pk for order in [*ready, *partial, rejects]}
        scheduled = [o for o in active if o.pk not in picked]
        prior_patients = [linked.patient]
        for order in ready[1:3] + rng.sample(scheduled, len(scheduled)):
            if len(prior_patients) == PRIOR_PATIENT_COUNT:
                break
            if order.patient not in prior_patients:
                prior_patients.append(order.patient)
        prior_months = [list(LINKED_PRIOR_MONTHS)] + [
            [rng.randint(6, 24)] for _ in prior_patients[1:]
        ]
        priors = [
            {"stage": PRIOR, "order": None, "patient": patient, "months": months}
            for patient, months_list in zip(prior_patients, prior_months)
            for months in months_list
        ]
        for item, indication in zip(priors, PRIOR_INDICATIONS):
            item["indication"] = indication
            item["physician"] = rng.choice(REFERRING_PHYSICIANS)

        def current(stage, order, **extra):
            return {"stage": stage, "order": order, "patient": order.patient, **extra}

        others = [slot for slot in SLOTS if slot != "stroke"]
        plan = [
            current(READY, linked, linked=True),
            *priors[: len(LINKED_PRIOR_MONTHS)],
            current(REJECTS, rejects, slots=["stroke"]),
            current(READY, ready[1], lesion="none"),
            *[current(READY, order) for order in ready[2:]],
            *[
                current(
                    PARTIAL,
                    order,
                    slots=["stroke", *rng.sample(others, rng.randint(1, 2))],
                )
                for order in partial
            ],
            *priors[len(LINKED_PRIOR_MONTHS) :],
        ]
        for index, item in enumerate(plan):
            item["seed"] = index
        return plan

    def seedStudy(self, item, number, total, model, slices, source, desk, tech):
        started = time.perf_counter()
        prefix = f"[{number}/{total}] {item['stage']}"
        try:
            with transaction.atomic():
                order = item["order"] or self.getPriorOrder(item, desk)
                prefix = f"{prefix} {order.accession_number}"
                if Instance.objects.filter(
                    study=order.study, deleted_at__isnull=True
                ).exists():
                    item["order"] = order
                    self.stdout.write(f"{prefix}: already has images")
                    return
                if item["stage"] == PRIOR:
                    slices = min(slices, PRIOR_SLICES)
                count = self.fillStudy(item, order, model, slices, source, tech)
        except Exception as exc:  # one bad study never stops the rest
            self.stdout.write(self.style.ERROR(f"{prefix}: failed ({exc})"))
            return
        # set only after commit: a rolled-back prior order no longer exists
        item["order"] = order
        item["filled"] = True
        seconds = time.perf_counter() - started
        self.stdout.write(f"{prefix}: {count} files uploaded ({seconds:.0f} s)")

    def getPriorOrder(self, item, desk):
        patient, indication = item["patient"], item["indication"]
        order = Order.objects.filter(
            patient=patient, clinical_indication=indication
        ).first()
        if order is None:
            created_at = timezone.now() - timedelta(days=round(item["months"] * 30.44))
            order = createOrder(
                patient=patient,
                priority=PriorityEnum.ROUTINE.value,
                clinical_indication=indication,
                referring_physician=item["physician"],
                created_by=desk,
                on_date=timezone.localdate(created_at),
            )
            Order.objects.filter(pk=order.pk).update(
                created_at=created_at, updated_at=created_at
            )
            order.refresh_from_db()
        return order

    def fillStudy(self, item, order, model, slices, source, tech) -> int:
        patient = order.patient
        fields = {
            "PatientID": patient.mrn,
            "PatientName": f"{patient.last_name.upper()}^{patient.first_name}",
            "PatientBirthDate": patient.birth_date.strftime("%Y%m%d"),
            "PatientSex": patient.sex,
            "AccessionNumber": order.accession_number,
            "StudyDate": getExamDate(order).strftime("%Y%m%d"),
        }
        if source is not None:
            datasets = self.readSource(source, fields)
        else:
            datasets = buildStudy(
                model,
                patient_id=fields["PatientID"],
                patient_name=fields["PatientName"],
                patient_birth_date=fields["PatientBirthDate"],
                patient_sex=fields["PatientSex"],
                accession_number=fields["AccessionNumber"],
                study_date=fields["StudyDate"],
                seed=item["seed"],
                slices=slices,
                lesion=item.get("lesion", "auto"),
                slots=item.get("slots"),
            )
        extras: list = []
        if source is None and item.get("slots") is None:  # ready and prior: in full
            datasets, extras = toFullProtocol(datasets)
        study = order.study
        files = [
            datasetToBytes(ds)
            for slot_datasets in [*datasets.values(), extras]
            for ds in slot_datasets
        ]
        if item["stage"] == REJECTS:
            stroke = datasets["stroke"]
            files += [datasetToBytes(corrupt(stroke[0], kind)) for kind in REJECT_KINDS]
            # the same image again: rejected as duplicate_instance
            files.append(datasetToBytes(stroke[-1]))
        for data in files:
            self.uploadFile(study, data, tech)
        self.tagSeries(study, datasets)
        if item["stage"] in (READY, PRIOR):
            self.completeStudy(study, tech)
        return len(files)

    def tagSeries(self, study, datasets):
        """Tag each slot's first series (the tag view's write, no audit: seed data;
        the import tags most by SeriesDescription already); the rest stay untagged."""
        for slot, slot_datasets in datasets.items():
            study.series.filter(
                series_instance_uid=slot_datasets[0].SeriesInstanceUID
            ).update(slot=slot)

    def readSource(self, source, fields):
        """The folder's files per slot, with the patient fields rewritten."""
        datasets = {}
        for slot in SLOTS:
            slot_datasets = []
            for path in sorted((source / slot).glob("*.dcm")):
                with path.open("rb") as handle:
                    if not hasDicomMagic(handle):
                        continue
                    ds = pydicom.dcmread(handle)
                for keyword, value in fields.items():
                    setattr(ds, keyword, value)
                slot_datasets.append(ds)
            if slot_datasets:
                datasets[slot] = slot_datasets
        if not datasets:
            raise CommandError(f"No DICOM files in {source}/<slot>/.")
        return datasets

    def uploadFile(self, study, data, tech):
        """The import's write path for a known study: find (and auto-tag) the series,
        store, then process synchronously."""
        upload = ContentFile(data, name="upload.dcm")
        header = readSeriesHeader(upload)
        if header is None:
            raise CommandError("invalid_dicom")
        instance, _, error_code = storeUploadedInstance(
            getOrCreateSeries(study, header), upload, tech
        )
        if error_code is not None:
            raise CommandError(error_code)
        processInstanceNow(instance.pk)

    def completeStudy(self, study, tech):
        """The complete-study view's writes (no audit row: seed data)."""
        study = lockStudy(study.pk)
        setOrderStatus(study.order, OrderStatusEnum.READY_FOR_READ.value)
        study.completed_at = min(
            study.order.created_at + timedelta(minutes=40), timezone.now()
        )
        study.completed_by = tech
        study.save(update_fields=["completed_at", "completed_by", "updated_at"])

    def linkComparison(self, plan):
        """Link the newest prior of the one "linked" study, only in a run that
        filled it or one of its priors (a link cleared in the UI stays cleared)."""
        linked = next((item for item in plan if item.get("linked")), None)
        if linked is None or linked["order"] is None:
            return
        group = [item for item in plan if item["patient"] == linked["patient"]]
        study = linked["order"].study
        study.refresh_from_db()
        if not any(item.get("filled") for item in group):
            return
        if study.comparison_study_id is not None or not hasReadyInstances(study):
            return
        prior = findPriorStudies(study).first()
        if prior is not None:
            study.comparison_study = prior
            study.save(update_fields=["comparison_study", "updated_at"])
            self.stdout.write(
                f"Linked {linked['order'].accession_number} to prior "
                f"{prior.order.accession_number}."
            )

    def seedUnmatched(self, model, tech):
        """Two Mismatch worklist rows through the real import path (importInstance):
        an unknown accession (no_order) and a known accession with another demo
        patient's MRN (patient_mismatch). Each header names a scheduled demo order's
        patient, so it can be attached to that patient's order. Skipped per sample
        when it already exists."""
        scheduled = [
            order
            for order in getDemoOrders()
            if order.status == OrderStatusEnum.SCHEDULED.value
            and not Instance.objects.filter(study=order.study).exists()
        ]
        if len(scheduled) < 3:
            self.stdout.write("Mismatch samples skipped: not enough scheduled orders.")
            return
        attach_to = scheduled[-1]
        accession_owner = next(
            o for o in reversed(scheduled[:-1]) if o.patient_id != attach_to.patient_id
        )
        samples = [
            (UnmatchedReasonEnum.NO_ORDER.value, UNMATCHED_SAMPLE_ACCESSION),
            (
                UnmatchedReasonEnum.PATIENT_MISMATCH.value,
                accession_owner.accession_number,
            ),
        ]
        for number, (reason, accession) in enumerate(samples):
            if UnmatchedStudy.objects.filter(reason=reason).exists():
                self.stdout.write(f"Mismatch sample {reason}: already there")
                continue
            patient = attach_to.patient
            datasets = buildStudy(
                model,
                patient_id=patient.mrn,
                patient_name=f"{patient.last_name.upper()}^{patient.first_name}",
                patient_birth_date=patient.birth_date.strftime("%Y%m%d"),
                patient_sex=patient.sex,
                accession_number=accession,
                study_date=timezone.localdate().strftime("%Y%m%d"),
                seed=900 + number,
                slices=UNMATCHED_SLICES,
                slots=["stroke"],
            )
            for slot_datasets in datasets.values():
                for ds in slot_datasets:
                    upload = ContentFile(datasetToBytes(ds), name="upload.dcm")
                    header = readImportHeader(upload)
                    if header is None:
                        raise CommandError("invalid_dicom")
                    outcome = importInstance(upload, header, tech)
                    if outcome["result"] != "unmatched":
                        raise CommandError(f"Mismatch sample {reason} matched")
            self.stdout.write(
                f"Mismatch sample {reason}: attach it to {attach_to.accession_number}"
            )

    def printSummary(self, plan):
        ready_filter = Q(
            instances__status=InstanceStatusEnum.READY.value,
            instances__deleted_at__isnull=True,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"\n{'Stage':<17}{'Accession':<19}{'MRN':<9}{'Series':>7}"
                f"{'Ready':>7}{'Rejected':>10}  Comparison"
            )
        )
        for item in plan:
            order = item["order"]
            if order is None:
                continue
            study = order.study
            study.refresh_from_db()
            counts = Instance.objects.filter(
                study=study, deleted_at__isnull=True
            ).aggregate(
                ready=Count("id", filter=Q(status=InstanceStatusEnum.READY.value)),
                rejected=Count(
                    "id", filter=Q(status=InstanceStatusEnum.REJECTED.value)
                ),
            )
            filled = study.series.annotate(
                n=Count("instances", filter=ready_filter)
            ).filter(n__gt=0)
            stage = item["stage"]
            if stage == PRIOR:
                stage = f"prior {item['months']} mo"
            comparison = "linked" if study.comparison_study_id else ""
            self.stdout.write(
                f"{stage:<17}{order.accession_number:<19}{order.patient.mrn:<9}"
                f"{filled.count():>7}{counts['ready']:>7}{counts['rejected']:>10}"
                f"  {comparison}"
            )
        # the dev default password is shown only in dev; never a real one
        heading = "Logins (password Vaipacs@123):" if settings.DEBUG else "Logins:"
        self.stdout.write(self.style.SUCCESS(f"\n{heading}"))
        for email, role in STAFF_LOGINS:
            self.stdout.write(f"  {email:<12} {role}")
