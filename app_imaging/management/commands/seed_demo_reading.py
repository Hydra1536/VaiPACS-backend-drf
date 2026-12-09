from collections import defaultdict

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app_auth.models import User
from app_exchange.enums import RiskFactorEnum
from app_exchange.models import (
    ExportClinicalInfo,
    ExportSelection,
    ExportSelectionItem,
)
from app_exchange.utils import getDefaultSeries
from app_exchange.v1_api.views.selection_views import getSelectionPicks
from app_imaging.enums import (
    ANNOTATION_COLORS,
    AnnotationKindEnum,
    BurnedInEnum,
    InstanceStatusEnum,
    SeriesSlotEnum,
)
from app_imaging.management.commands.seed_demo_studies import (
    READY,
    getDemoOrders,
)
from app_imaging.management.commands.seed_demo_studies import (
    Command as SeedStudiesCommand,
)
from app_imaging.models import Annotation, Instance
from app_imaging.utils import (
    computeRulerMm,
    hasReadyInstances,
    lockStudy,
    validateGeometry,
)
from app_report.models import Report
from app_report.utils import (
    addReportAddendum,
    getDefaultTemplate,
    sectionsFromTemplate,
    signReport,
)
from app_ris.enums import OrderStatusEnum
from app_ris.management.commands.seed_demo import ORDER_COUNT
from utils_common.seed_utils import assertSeedAllowed

# Synthetic demo text only: no names, dates or identifiers.
RAD, RAD1 = "rad@g.com", "rad1@g.com"
STROKE = SeriesSlotEnum.STROKE.value
ARROW = AnnotationKindEnum.ARROW.value
CIRCLE = AnnotationKindEnum.CIRCLE.value
RECT = AnnotationKindEnum.RECT.value
LINE = AnnotationKindEnum.LINE.value
# (image index, author, kind, geometry as fractions of columns/rows, label);
# radius is a fraction of the smaller side
SHAPES = [
    (0, RAD, ARROW, {"from": [0.3, 0.25], "to": [0.42, 0.38]}, "Area of interest"),
    (0, RAD, CIRCLE, {"center": [0.6, 0.45], "radius": 0.06}, "Compare with ADC"),
    (0, RAD, LINE, {"from": [0.25, 0.5], "to": [0.75, 0.5]}, "Width"),
    (1, RAD, RECT, {"x": 0.55, "y": 0.55, "w": 0.15, "h": 0.12}, "Region A"),
    (
        1,
        RAD,
        AnnotationKindEnum.POLYGON.value,
        {"points": [[0.35, 0.55], [0.45, 0.5], [0.5, 0.62], [0.4, 0.68]]},
        "Outline",
    ),
    (
        2,
        RAD,
        AnnotationKindEnum.FREEHAND.value,
        {"points": [[0.3, 0.6], [0.34, 0.56], [0.4, 0.55], [0.46, 0.58], [0.5, 0.64]]},
        "Margin",
    ),
    (2, RAD1, CIRCLE, {"center": [0.45, 0.4], "radius": 0.05}, "Second look"),
]
DRAFT_TEXTS = {
    "clinical_information": "Acute neurological deficit; stroke protocol requested.",
    "findings": (
        "Focal area of restricted diffusion marked on the DWI images (see "
        "annotations). ADC correlation pending. No haemorrhage seen so far."
    ),
}
SIGNED_TEXTS = {
    "clinical_information": "Suspected acute stroke; MRI brain stroke protocol.",
    "comparison": "No prior imaging available for comparison.",
    "findings": (
        "No restricted diffusion to suggest acute infarction. No intracranial "
        "haemorrhage, mass effect or midline shift. Ventricles and sulci are within "
        "normal limits. Normal flow voids."
    ),
    "impression": "No acute intracranial abnormality.",
}
FALLBACK_TEXT = "Not applicable."
ADDENDUM_TEXT = (
    "Findings discussed with the referring team by phone. No change to the impression."
)
# (history, risk factors) per export selection
CLINICAL_INFO = {
    "B": (
        "Known hypertension and type 2 diabetes on treatment.",
        [RiskFactorEnum.HYPERTENSION.value, RiskFactorEnum.DIABETES.value],
    ),
    "C": (
        "Atrial fibrillation; a previous transient ischaemic attack.",
        [
            RiskFactorEnum.ATRIAL_FIBRILLATION.value,
            RiskFactorEnum.PRIOR_STROKE_TIA.value,
        ],
    ),
}


def scaleGeometry(kind, geometry, rows, columns) -> dict:
    """Fractions of the image size -> image pixels (1 dp)."""

    def point(xy):
        return [round(xy[0] * columns, 1), round(xy[1] * rows, 1)]

    if kind == CIRCLE:
        radius = round(geometry["radius"] * min(rows, columns), 1)
        return {"center": point(geometry["center"]), "radius": radius}
    if kind == RECT:
        return {
            "x": round(geometry["x"] * columns, 1),
            "y": round(geometry["y"] * rows, 1),
            "w": round(geometry["w"] * columns, 1),
            "h": round(geometry["h"] * rows, 1),
        }
    if "points" in geometry:
        return {"points": [point(xy) for xy in geometry["points"]]}
    return {"from": point(geometry["from"]), "to": point(geometry["to"])}


def getImagesBySlot(study) -> dict:
    """Ready, non-burned-in images of the tagged series per slot (upload order), in
    viewer order."""
    images = (
        Instance.objects.filter(
            study=study,
            status=InstanceStatusEnum.READY.value,
            deleted_at__isnull=True,
            series__slot__isnull=False,
        )
        .exclude(burned_in=BurnedInEnum.YES.value)
        .select_related("series")
        .order_by("series__display_order", "sort_key", "created_at", "id")
    )
    by_slot: dict = defaultdict(list)
    for image in images:
        by_slot[image.series.slot].append(image)
    return by_slot


def pickMiddle(images, count) -> list:
    start = max(len(images) // 2 - count // 2, 0)
    return images[start : start + count]


def pickAcrossSeries(study, series_count=2) -> list:
    """The middle image of each of the first series_count series with images."""
    by_slot = getImagesBySlot(study)
    return [pickMiddle(images, 1)[0] for images in by_slot.values()][:series_count]


def hasReadingData(study) -> bool:
    return (
        Annotation.objects.filter(instance__study=study).exists()
        or Report.objects.filter(study=study).exists()
        or ExportSelection.objects.filter(study=study).exists()
    )


def fillSections(template, texts, fallback="") -> list:
    """The template's sections with texts; else the default text, else fallback."""
    return [
        {**item, "text": texts.get(item["key"]) or item["text"] or fallback}
        for item in sectionsFromTemplate(template)
    ]


class Command(BaseCommand):
    help = (
        "Demo seed (APP_DEBUG=True or ALLOW_DEMO_SEED=true): reading data on the seed_demo_studies "
        "ready-for-read studies - A: annotations of every kind (rad@g.com, one by "
        "rad1@g.com) and a draft report; B: a signed report with an addendum and an "
        "export selection; C (the study with a linked comparison): an export "
        "selection with comparison images. Idempotent: a study that already has "
        "annotations, a report or an export selection is skipped."
    )

    def handle(self, *args, **options):
        assertSeedAllowed("seed_demo_reading")
        call_command("seed_clinical_roles", stdout=self.stdout)
        users = {u.email: u for u in User.objects.filter(email__in=[RAD, RAD1])}
        if len(users) < 2:
            raise CommandError(
                "Demo staff not found: run `python manage.py seed_demo` first."
            )
        studies = self.getReadyStudies()
        if not studies:
            self.stdout.write(
                "No ready-for-read demo studies: run "
                "`python manage.py seed_demo_studies` first."
            )
            return

        linked = next((s for s, _ in studies if s.comparison_study_id), None)
        others = [(s, lesion) for s, lesion in studies if s != linked]
        # B gets the normal-brain study (signed as normal) when there is one
        normal = next((s for s, lesion in others if lesion == "none"), None)
        study_b = normal or (others[1][0] if len(others) > 1 else None)
        study_a = next((s for s, _ in others if s != study_b), None)
        roles = [
            ("A", study_a, self.seedStudyA),
            ("B", study_b, self.seedStudyB),
            ("C", linked, self.seedStudyC),
        ]
        self.stdout.write(self.style.SUCCESS("\nReading data"))
        for role, study, seed in roles:
            if study is None:
                self.stdout.write(f"  {role}: no suitable study")
                continue
            if hasReadingData(study):
                result = "already has reading data: skipped"
            else:
                with transaction.atomic():
                    result = seed(lockStudy(study.pk), users)
            self.stdout.write(f"  {role} {study.order.accession_number}: {result}")

    def getReadyStudies(self) -> list:
        """[(study, lesion)] of seed_demo_studies' ready studies, in its plan order."""
        orders = getDemoOrders()
        if len(orders) < ORDER_COUNT:
            return []
        plan = SeedStudiesCommand().getPlan(orders)
        studies = []
        for item in plan:
            if item["stage"] != READY:
                continue
            study = item["order"].study
            # B's order is reported after the first run: keep it so roles stay put
            if (
                study.completed_at is not None
                and item["order"].status != OrderStatusEnum.CANCELLED.value
                and hasReadyInstances(study)
            ):
                studies.append((study, item.get("lesion", "auto")))
        return studies

    def seedStudyA(self, study, users) -> str:
        images = pickMiddle(getImagesBySlot(study)[STROKE], 3)
        if not images:
            return "no ready stroke images: skipped"
        for index, (image_index, email, kind, fractions, label) in enumerate(SHAPES):
            image = images[image_index % len(images)]
            geometry = scaleGeometry(kind, fractions, image.rows, image.columns)
            error = validateGeometry(kind, geometry, image.rows, image.columns)
            if error:
                raise CommandError(f"Bad seed geometry ({kind}): {error}")
            Annotation.objects.create(
                instance=image,
                author=users[email],
                kind=kind,
                geometry=geometry,
                label=label,
                color=ANNOTATION_COLORS[index % len(ANNOTATION_COLORS)],
                measurement_mm=(
                    computeRulerMm(geometry, image) if kind == LINE else None
                ),
            )
        template = getDefaultTemplate(study.order.procedure)
        Report.objects.create(
            study=study,
            template=template,
            sections=fillSections(template, DRAFT_TEXTS),  # impression left blank
            author=users[RAD],
        )
        return (
            f"{len(SHAPES)} annotations on {len(images)} stroke images "
            f"({len(SHAPES) - 1} by {RAD}, 1 by {RAD1}); draft report by {RAD}"
        )

    def seedStudyB(self, study, users) -> str:
        if study.order.status != OrderStatusEnum.READY_FOR_READ.value:
            return f"order is {study.order.status}, not ready_for_read: skipped"
        rad = users[RAD]
        template = getDefaultTemplate(study.order.procedure)
        report = Report.objects.create(
            study=study,
            template=template,
            sections=fillSections(template, SIGNED_TEXTS, FALLBACK_TEXT),
            author=rad,
        )
        # the sign view's checks hold: draft, author, current version, order
        # ready_for_read, findings + impression filled (SIGNED_TEXTS)
        signReport(report, study, rad)
        addReportAddendum(report, ADDENDUM_TEXT, rad)
        count = self.createSelection("B", study, rad, [])
        return (
            f"report signed by {RAD} + 1 addendum (amended), study locked, order "
            f"reported; export selection {count} images"
        )

    def seedStudyC(self, study, users) -> str:
        comparison = pickAcrossSeries(study.comparison_study)
        count = self.createSelection("C", study, users[RAD], comparison)
        return (
            f"export selection {count - len(comparison)} current + "
            f"{len(comparison)} comparison images"
        )

    def createSelection(self, role, study, user, comparison) -> int:
        """What the selection PUT saves, checked by its own validation: every
        default (tagged) series whole, plus the given comparison images."""
        error, picks = getSelectionPicks(
            study,
            {
                "items": [
                    {"series_id": series_id, "all": True, "instance_ids": []}
                    for series_id in getDefaultSeries(study)
                ],
                "comparison_items": [
                    {"series_id": i.series_id, "all": False, "instance_ids": [i.pk]}
                    for i in comparison
                ],
            },
        )
        if error is not None:
            raise CommandError(f"Bad seed export selection: {error.data}")
        image_ids = picks["items"] + picks["comparison_items"]
        selection = ExportSelection.objects.create(
            study=study, include_annotations=True, updated_by=user
        )
        ExportSelectionItem.objects.bulk_create(
            ExportSelectionItem(selection=selection, instance_id=instance_id)
            for instance_id in image_ids
        )
        history, risk_factors = CLINICAL_INFO[role]
        ExportClinicalInfo.objects.create(
            selection=selection,
            indication=study.order.clinical_indication,
            history=history,
            risk_factors=risk_factors,
            updated_by=user,
        )
        return len(image_ids)
