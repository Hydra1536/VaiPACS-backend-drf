import hashlib
import secrets
from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.db.models import Count
from django.utils import timezone

from app_exchange.enums import ExportPartEnum, Hl7StatusEnum
from app_exchange.models import (
    ExportSelection,
    ExportSelectionItem,
    Hl7Message,
    ShareToken,
)
from app_imaging.enums import SERIES_SLOT_LABELS, BurnedInEnum, InstanceStatusEnum
from app_imaging.models import Instance
from app_imaging.utils import (
    READY_FILTER,
    getComparisonSummary,
    getExamDate,
    getOrderedSeries,
)

AGE_TOP_CODE = 90  # HIPAA Safe Harbor: ages over 89 are aggregated
INSTANCE_ORDER = ("sort_key", "created_at", "id")
CURRENT = ExportPartEnum.CURRENT.value
COMPARISON = ExportPartEnum.COMPARISON.value


def ageBand(birth_date, on_date) -> str:
    """ "Age 51", or "Age 90+" from 90; on_date is the exam date."""
    # Owner rule (2026-12-01): no part of the DOB ever leaves VaiPacs; age leaves only via this.
    had_birthday = (on_date.month, on_date.day) >= (birth_date.month, birth_date.day)
    age = max(on_date.year - birth_date.year - (0 if had_birthday else 1), 0)
    return f"Age {AGE_TOP_CODE}+" if age >= AGE_TOP_CODE else f"Age {age}"


def getSendableInstances(**filters):
    """Ready, not deleted, not flagged burned-in: the images that may go out."""
    return (
        Instance.objects.filter(
            status=InstanceStatusEnum.READY.value, deleted_at__isnull=True, **filters
        )
        .exclude(burned_in=BurnedInEnum.YES.value)
        .order_by(*INSTANCE_ORDER)
    )


def getDefaultSeries(study) -> dict:
    """{series id: label} of the study's tagged (expected) series that have a ready
    image: picked whole before the first save. Nothing is required (2026-12-04):
    the radiologist may send any series."""
    rows = (
        study.series.filter(slot__isnull=False)
        .annotate(ready_count=Count("instances", filter=READY_FILTER))
        .filter(ready_count__gte=1)
        .order_by("display_order")
        .values_list("id", "slot")
    )
    return {series_id: SERIES_SLOT_LABELS[slot] for series_id, slot in rows}


def getSeriesGroups(study, picked, ready_counts) -> list[dict]:
    """One row per series of the study, in viewer order, with its picked images."""
    return [
        {
            "series_id": series.pk,
            "description": series.description,
            "modality": series.modality,
            "series_number": series.series_number,
            "slot": series.slot,
            "slot_label": SERIES_SLOT_LABELS.get(series.slot or ""),
            "ready_count": ready_counts.get(series.pk, 0),
            "instance_ids": picked[series.pk],
        }
        for series in getOrderedSeries(study)
    ]


def getSelectionData(study) -> dict:
    """
    ExportSelectionSerializer input; study comes from getStudyQueryset(). Items of
    an older comparison link and deleted images are left out. Before the first
    save, every sendable image of the tagged expected series is picked. No date of
    birth.
    """
    selection = (
        ExportSelection.objects.filter(study=study)
        .select_related("clinical_info")
        .first()
    )
    prior = study.comparison_study
    study_ids = [study.pk] + ([prior.pk] if prior else [])
    ready_counts = dict(
        Instance.objects.filter(
            study_id__in=study_ids,
            status=InstanceStatusEnum.READY.value,
            deleted_at__isnull=True,
        )
        .values("series_id")
        .annotate(count=Count("id"))
        .values_list("series_id", "count")
    )
    if selection is not None:
        rows = (
            ExportSelectionItem.objects.filter(
                selection=selection,
                instance__study_id__in=study_ids,
                instance__deleted_at__isnull=True,
            )
            .order_by(*(f"instance__{field}" for field in INSTANCE_ORDER))
            .values_list("instance__series_id", "instance_id")
        )
    else:  # the default: all of each tagged expected series
        rows = getSendableInstances(series_id__in=getDefaultSeries(study)).values_list(
            "series_id", "id"
        )
    picked: dict = defaultdict(list)
    for series_id, instance_id in rows:
        picked[series_id].append(instance_id)
    items = getSeriesGroups(study, picked, ready_counts)
    comparison_items = getSeriesGroups(prior, picked, ready_counts) if prior else []

    order = study.order
    patient = order.patient
    info = getattr(selection, "clinical_info", None)
    if info is None:  # pre-filled from the order until the first save
        clinical_info = {
            "indication": order.clinical_indication,
            "history": "",
            "risk_factors": [],
        }
    else:
        clinical_info = {
            "indication": info.indication,
            "history": info.history,
            "risk_factors": info.risk_factors,
        }
    return {
        "include_annotations": (
            selection.include_annotations if selection is not None else True
        ),
        "comparison_study": getComparisonSummary(study),
        "items": items,
        "comparison_items": comparison_items,
        "counts": {
            "current": sum(len(group["instance_ids"]) for group in items),
            "comparison": sum(len(group["instance_ids"]) for group in comparison_items),
        },
        "clinical_info": clinical_info,
        "patient": {
            "age_band": ageBand(patient.birth_date, getExamDate(order)),
            "sex": patient.sex,
        },
    }


# ------------------ phase 6: dispatch (docs/system-design-low-level.md §4.4, §4.5) ------------------


def hashToken(token) -> str:
    """Share tokens are stored as their sha256 hex only."""
    return hashlib.sha256(token.encode()).hexdigest()


def exportUid(uid) -> str:
    """A source DICOM UID -> its export UID, 2.25.<128-bit int of sha256(salt:uid)>
    (<= 44 characters): the same on every send, irreversible without the salt."""
    digest = hashlib.sha256(f"{settings.DEID_UID_SALT}:{uid}".encode()).digest()
    return f"2.25.{int.from_bytes(digest[:16], 'big')}"


def toDicomAge(age_band) -> str:
    """ageBand() as a DICOM AS value: "Age 51" -> "051Y", "Age 90+" -> "090Y"."""
    return f"{int(age_band.split()[1].rstrip('+')):03d}Y"


def getManifestAnnotations(image) -> list | None:
    """The scrubbed annotation snapshot of one current image (no author), or None."""
    return [
        {
            "kind": item["kind"],
            "geometry": item["geometry"],
            "label": item["label"]["text"] if item["label"] else None,
            "measurement_mm": item["measurement_mm"],
            "color": item["color"],
        }
        for item in image.get("annotations", [])
    ] or None


def buildManifest(snapshot) -> dict:
    """
    What the share link serves, frozen at dispatch time from the de-identified
    snapshot: the selected images per series with export UIDs, scrubbed series
    descriptions and annotations, plus the values the DICOM stream writes into each
    file (pseudonym, age as DICOM AS, export accession). instance_id is internal:
    the public manifest numbers the images 1..n instead.
    """
    header = snapshot["header"]
    given, family = header["pseudonym_name"].split(" ", 1)
    image_ids = [
        image["instance_id"]
        for part in (CURRENT, COMPARISON)
        for series in snapshot[part]["series"]
        for image in series["images"]
    ]
    rows = {
        row["id"]: row
        for row in Instance.objects.filter(pk__in=image_ids).values(
            "id",
            "sop_instance_uid",
            "rows",
            "columns",
            "study_id",
            "study__study_instance_uid",
            "series__series_instance_uid",
        )
    }
    manifest_series = []
    for part in (CURRENT, COMPARISON):
        is_current = part == CURRENT
        for series in snapshot[part]["series"]:
            if not series["images"]:
                continue
            first = rows[series["images"][0]["instance_id"]]
            manifest_series.append(
                {
                    "part": part,
                    "accession": header["export_accession"] if is_current else "",
                    "age": toDicomAge(snapshot[part]["age_band"]),
                    "study_description": header["procedure"] if is_current else "",
                    "study_instance_uid": exportUid(
                        first["study__study_instance_uid"] or first["study_id"]
                    ),
                    "series_instance_uid": exportUid(
                        first["series__series_instance_uid"]
                    ),
                    "description": series["description"],
                    "modality": series["modality"],
                    "series_number": series["series_number"],
                    "label": series["slot_label"],
                    "instances": [
                        {
                            "instance_id": str(image["instance_id"]),
                            "sop_instance_uid": exportUid(
                                rows[image["instance_id"]]["sop_instance_uid"]
                                or image["instance_id"]
                            ),
                            "rows": rows[image["instance_id"]]["rows"],
                            "columns": rows[image["instance_id"]]["columns"],
                            "annotations": (
                                getManifestAnnotations(image) if is_current else None
                            ),
                        }
                        for image in series["images"]
                    ],
                }
            )
    return {
        "accession": header["export_accession"],
        "patient": {
            "name": f"{family}^{given}",
            "id": header["pseudonym_code"],
            "sex": header["sex"],
        },
        "series": manifest_series,
    }


def issueShareToken(dispatch, snapshot) -> str:
    """
    The dispatch's one share link, valid for SHARE_TOKEN_TTL_HOURS, with its
    manifest (buildManifest). Returns the raw token: it only goes into the HL7
    body, never into the DB or logs.
    """
    token = secrets.token_urlsafe(32)
    ShareToken.objects.create(
        dispatch=dispatch,
        token_hash=hashToken(token),
        manifest=buildManifest(snapshot),
        expires_at=timezone.now() + timedelta(hours=settings.SHARE_TOKEN_TTL_HOURS),
    )
    return token


def getActiveDispatch(study, report_version, resend=False) -> str | None:
    """
    The error code that blocks a new dispatch of the study, or None: a pending or
    sent message -> dispatch_in_progress; this report version already acked ->
    already_dispatched, unless resend (the owner's "Send again": the same version
    goes out again with the current selection and annotations).
    """
    messages = Hl7Message.objects.filter(dispatch__study=study)
    in_flight = [Hl7StatusEnum.PENDING.value, Hl7StatusEnum.SENT.value]
    if messages.filter(status__in=in_flight).exists():
        return "dispatch_in_progress"
    if (
        not resend
        and messages.filter(
            status=Hl7StatusEnum.ACKED.value, dispatch__report_version=report_version
        ).exists()
    ):
        return "already_dispatched"
    return None
