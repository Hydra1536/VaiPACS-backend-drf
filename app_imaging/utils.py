import hashlib
import json
import logging
import math
import uuid
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal

import pydicom
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from rest_framework import status

from app_imaging.enums import (
    PROCEDURE_SERIES,
    SERIES_SLOT_LABELS,
    AnnotationKindEnum,
    InstanceStatusEnum,
    UnmatchedReasonEnum,
)
from app_imaging.models import (
    Instance,
    Series,
    Study,
    UnmatchedInstance,
    UnmatchedStudy,
)
from app_ris.enums import PROCEDURE_LABELS, OrderStatusEnum
from app_ris.models import Order
from utils_common.response_utils import getErrorResponse

logger = logging.getLogger(__name__)

WRITE_ERROR_MSGS = {
    "order_cancelled": "This order was cancelled.",
    "series_locked": "The report is signed; images are locked.",
}
DUPLICATE = "duplicate"  # import result: the SOPInstanceUID is already there
DICOM_MAGIC_OFFSET = 128
DICOM_MAGIC = b"DICM"
INT32_MAX = 2**31 - 1
READY_FILTER = Q(
    instances__status=InstanceStatusEnum.READY.value,
    instances__deleted_at__isnull=True,
)


def createStudyForOrder(order) -> Study:
    """The order's (empty) study with its own StudyInstanceUID; series come from
    uploads. Idempotent (re-sends)."""
    study, _ = Study.objects.get_or_create(order=order)
    return study


def onOrderCreated(sender, order, **kwargs):
    """order_created receiver: runs inside the order-create transaction."""
    createStudyForOrder(order)


def getStorageKey(series, instance_id, suffix) -> str:
    """studies/<study_uuid>/<series_uuid>/<instance_uuid>.<suffix>: UUIDs only."""
    return f"studies/{series.study_id}/{series.pk}/{instance_id}.{suffix}"


def hasDicomMagic(upload) -> bool:
    """Bytes 128-131 are "DICM" (DICOM Part 10); the extension is never trusted."""
    upload.seek(DICOM_MAGIC_OFFSET)
    magic = upload.read(len(DICOM_MAGIC))
    upload.seek(0)
    return magic == DICOM_MAGIC


def readHeaderDataset(upload):
    """The upload's header (no pixel data), or None when it can't be read."""
    try:
        return pydicom.dcmread(upload, stop_before_pixels=True)
    except Exception:
        return None
    finally:
        upload.seek(0)


def getHeaderText(dataset, keyword, max_length) -> str:
    try:
        return str(dataset.get(keyword, "") or "").strip()[:max_length]
    except Exception:
        return ""


def readSeriesHeader(upload) -> dict | None:
    """The upload's series tags as Series fields, or None when the header can't be
    read or has no usable SeriesInstanceUID. Values are PHI-adjacent: never logged."""
    dataset = readHeaderDataset(upload)
    return getSeriesFields(dataset) if dataset is not None else None


def readImportHeader(upload) -> dict | None:
    """readSeriesHeader plus the tags the import matches on (PHI: never logged)."""
    dataset = readHeaderDataset(upload)
    series = getSeriesFields(dataset) if dataset is not None else None
    if series is None:
        return None
    return {
        "series": series,
        "accession_number": getHeaderText(dataset, "AccessionNumber", 64),
        "patient_id": getHeaderText(dataset, "PatientID", 64),
        "patient_name": getHeaderText(dataset, "PatientName", 200),
        "study_instance_uid": getHeaderText(dataset, "StudyInstanceUID", 64),
        "sop_instance_uid": getHeaderText(dataset, "SOPInstanceUID", 64),
    }


def getSeriesFields(dataset) -> dict | None:
    try:
        series_uid = str(dataset.get("SeriesInstanceUID", "") or "").strip()
        number = dataset.get("SeriesNumber")
        series_number = int(number) if number not in (None, "") else None
    except Exception:
        return None
    if not series_uid or len(series_uid) > 64:
        return None
    if series_number is not None and abs(series_number) > INT32_MAX:
        series_number = None
    return {
        "series_instance_uid": series_uid,
        "description": str(dataset.get("SeriesDescription", "") or "").strip()[:64],
        "modality": str(dataset.get("Modality", "") or "").strip()[:16],
        "series_number": series_number,
    }


def getAutoSlot(study, description) -> str | None:
    """The expected slot of the order's procedure whose label is this
    SeriesDescription (trimmed, case-insensitive), if no series holds it yet."""
    wanted = (description or "").strip().casefold()
    for slot, label in PROCEDURE_SERIES.get(study.order.procedure, []):
        if wanted and label.casefold() == wanted:
            return None if study.series.filter(slot=slot).exists() else slot
    return None


def getOrCreateSeries(study, header) -> Series:
    """The study's series with this SeriesInstanceUID, created on first sight and
    then tagged by getAutoSlot (import and attach; staff can retag it)."""
    uid = header["series_instance_uid"]
    series = Series.objects.filter(study=study, series_instance_uid=uid).first()
    if series is not None:
        return series
    slot = getAutoSlot(study, header["description"])
    while True:  # at most twice: with the slot, then without it
        try:
            with transaction.atomic():
                return Series.objects.create(
                    study=study,
                    display_order=study.series.count() + 1,
                    slot=slot,
                    **header,
                )
        except IntegrityError:
            # a parallel upload created this series first, or took the slot
            if (
                slot is None
                or Series.objects.filter(study=study, series_instance_uid=uid).exists()
            ):
                return Series.objects.get(study=study, series_instance_uid=uid)
            slot = None


def getStudyWriteErrorCode(study, order) -> str | None:
    """Why the study's images can't change any more, or None."""
    if order.status == OrderStatusEnum.CANCELLED.value:
        return "order_cancelled"
    if study.locked_at is not None:
        return "series_locked"
    return None


def getWriteErrorResponse(code):
    return getErrorResponse(WRITE_ERROR_MSGS[code], code, status.HTTP_409_CONFLICT)


def getStudyWriteError(study, order):
    """A 409 response when the study's images can't change any more, else None."""
    code = getStudyWriteErrorCode(study, order)
    return getWriteErrorResponse(code) if code else None


def lockStudy(study_id):
    """The study and its order, row-locked (call inside transaction.atomic)."""
    return (
        Study.objects.select_related("order")
        .select_for_update()
        .filter(pk=study_id)
        .first()
    )


def setOrderStatus(order, new_status) -> list:
    """Move the order to new_status (bumps its version); returns [old, new] for audit."""
    old_status = order.status
    order.status = new_status
    order.version += 1
    order.save(update_fields=["status", "version", "updated_at"])
    return [old_status, new_status]


def getSopInstance(study, sop_instance_uid):
    """The study's live, not rejected instance with this SOPInstanceUID, or None. A
    rejected one is soft-deleted first so a corrected file can be re-sent."""
    live = Instance.objects.filter(
        study=study, sop_instance_uid=sop_instance_uid, deleted_at__isnull=True
    )
    now = timezone.now()
    live.filter(status=InstanceStatusEnum.REJECTED.value).update(
        deleted_at=now, updated_at=now
    )
    return live.first()


def storeUploadedInstance(series, upload, uploaded_by, sop_instance_uid=None):
    """
    Store one DICOM file (already size- and magic-checked) and create its Instance
    in `processing`; the first upload moves the order scheduled -> images_uploading.
    Returns (instance, order_status_change or None, error_code or None). On an
    error code (order cancelled / study locked meanwhile) nothing is kept.
    With sop_instance_uid (import, attach) the row carries it from creation: an
    image already in the study is error code DUPLICATE with that instance, and
    nothing is kept. The caller enqueues processInstance (or runs processInstanceNow).
    """
    sop_instance_uid = sop_instance_uid or None  # "" never collides
    instance_id = uuid.uuid4()
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    dicom_key = default_storage.save(getStorageKey(series, instance_id, "dcm"), upload)
    instance, status_change = None, None
    try:
        with transaction.atomic():
            study = lockStudy(series.study_id)
            order = study.order
            error_code = getStudyWriteErrorCode(study, order)
            if error_code is None and sop_instance_uid:
                instance = getSopInstance(study, sop_instance_uid)
                error_code = DUPLICATE if instance is not None else None
            if error_code is None:
                try:
                    with transaction.atomic():
                        instance = Instance.objects.create(
                            id=instance_id,
                            series=series,
                            study=study,
                            sop_instance_uid=sop_instance_uid,
                            dicom_key=dicom_key,
                            sha256=digest.hexdigest(),
                            size_bytes=upload.size,
                            uploaded_by=uploaded_by,
                        )
                except IntegrityError:  # a concurrent write took the SOP first
                    if not sop_instance_uid:
                        raise
                    instance = getSopInstance(study, sop_instance_uid)
                    error_code = DUPLICATE
            if error_code is None and order.status == OrderStatusEnum.SCHEDULED.value:
                status_change = setOrderStatus(
                    order, OrderStatusEnum.IMAGES_UPLOADING.value
                )
    except Exception:
        default_storage.delete(dicom_key)
        raise
    if error_code is not None:
        default_storage.delete(dicom_key)
        return (instance if error_code == DUPLICATE else None), None, error_code
    return instance, status_change, None


# ------------------ import by accession and the Mismatch worklist ------------------


def isSamePatient(header_patient_id, mrn) -> bool:
    """DICOM PatientID vs the order's MRN (trimmed, case-insensitive)."""
    return (header_patient_id or "").strip().casefold() == mrn.strip().casefold()


def getSha256(upload) -> str:
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    return digest.hexdigest()


def importInstance(upload, header, uploaded_by) -> dict:
    """
    Import one checked file (size, DICM, readImportHeader). The header's
    AccessionNumber finds the order; with the same patient and a writable study the
    file joins it (the caller enqueues processInstance).
    Otherwise it is kept for the Mismatch worklist. A SOPInstanceUID already in the
    study (or in the same Mismatch row) is stored nothing. Returns
    {"result": "matched", "instance", "series", "study", "status_change"},
    {"result": "unmatched", "unmatched", "reason"},
    {"result": "duplicate", "instance", "study"} or
    {"result": "duplicate", "unmatched"}.
    """
    accession = header["accession_number"]
    order = (
        Order.objects.select_related("patient")
        .filter(accession_number=accession, patient__deleted_at__isnull=True)
        .first()
        if accession
        else None
    )
    if order is None:
        reason = UnmatchedReasonEnum.NO_ORDER.value
    elif not isSamePatient(header["patient_id"], order.patient.mrn):
        reason = UnmatchedReasonEnum.PATIENT_MISMATCH.value
    else:
        reason = UnmatchedReasonEnum.ORDER_CLOSED.value
        study = createStudyForOrder(order)
        # a completed study takes no more imports (owner rule 2026-12-04): reopen it first
        if getStudyWriteErrorCode(study, order) is None and study.completed_at is None:
            # a SOP already in the study (any series) is a duplicate: check it
            # before a new series is made.
            # shortcut: unlocked pre-check; two parallel copies of one SOP in two
            # new series can leave one empty series (storeUploadedInstance still
            # answers duplicate under the study lock); fine unless senders do that
            sop_uid = header["sop_instance_uid"]
            existing = getSopInstance(study, sop_uid) if sop_uid else None
            if existing is not None:
                return {"result": DUPLICATE, "instance": existing, "study": study}
            series = getOrCreateSeries(study, header["series"])
            instance, status_change, error_code = storeUploadedInstance(
                series, upload, uploaded_by, header["sop_instance_uid"]
            )
            if error_code == DUPLICATE:
                return {"result": DUPLICATE, "instance": instance, "study": study}
            if error_code is None:  # else closed meanwhile: keep it as unmatched
                return {
                    "result": "matched",
                    "instance": instance,
                    "series": series,
                    "study": study,
                    "status_change": status_change,
                }
    unmatched, duplicate = storeUnmatchedInstance(upload, header, reason, uploaded_by)
    if duplicate:
        return {"result": DUPLICATE, "unmatched": unmatched}
    return {"result": "unmatched", "unmatched": unmatched, "reason": reason}


def getUnmatchedKey(unmatched_id, instance_id) -> str:
    """unmatched/<unmatched study uuid>/<uuid>.dcm: UUIDs only."""
    return f"unmatched/{unmatched_id}/{instance_id}.dcm"


def storeUnmatchedInstance(
    upload, header, reason, uploaded_by
) -> tuple[UnmatchedStudy, bool]:
    """Store the file under unmatched/ and add it to the UnmatchedStudy of its
    StudyInstanceUID + AccessionNumber (created on first sight with the header's
    name and MRN as read and this reason). Returns (row, duplicate): a SOP already
    in the row is stored nothing."""
    lookup = {
        "study_instance_uid": header["study_instance_uid"],
        "accession_number": header["accession_number"],
    }
    sha256 = getSha256(upload)
    instance_id = uuid.uuid4()
    with transaction.atomic():
        # row lock: waits for an attach or discard of the same group to finish
        unmatched = UnmatchedStudy.objects.select_for_update().filter(**lookup).first()
        if unmatched is None:
            try:
                with transaction.atomic():
                    unmatched = UnmatchedStudy.objects.create(
                        **lookup,
                        patient_name=header["patient_name"],
                        patient_id=header["patient_id"],
                        reason=reason,
                    )
            except IntegrityError:  # a parallel import created the group first
                unmatched = UnmatchedStudy.objects.select_for_update().get(**lookup)
        sop_instance_uid = header["sop_instance_uid"]
        if (
            sop_instance_uid
            and unmatched.instances.filter(sop_instance_uid=sop_instance_uid).exists()
        ):
            return unmatched, True
        file_key = default_storage.save(
            getUnmatchedKey(unmatched.pk, instance_id), upload
        )
        try:
            UnmatchedInstance.objects.create(
                id=instance_id,
                unmatched_study=unmatched,
                file_key=file_key,
                sop_instance_uid=sop_instance_uid,
                sha256=sha256,
                size_bytes=upload.size,
                uploaded_by=uploaded_by,
            )
            unmatched.save(update_fields=["updated_at"])
        except Exception:
            default_storage.delete(file_key)
            raise
    return unmatched, False


def deleteStoredFiles(keys):
    """Best effort (after commit): a missing file is already gone."""
    for key in keys:
        try:
            default_storage.delete(key)
        except OSError:
            logger.warning("Could not delete a stored unmatched file")


def markStudyIncomplete(study):
    study.completed_at = None
    study.completed_by = None
    study.save(update_fields=["completed_at", "completed_by", "updated_at"])


def getExamDate(order):
    return timezone.localtime(order.created_at).date()


def hasReadyInstances(study) -> bool:
    return Instance.objects.filter(
        study=study,
        status=InstanceStatusEnum.READY.value,
        deleted_at__isnull=True,
    ).exists()


def findPriorStudies(study):
    """Same patient, ordered earlier, not cancelled, >= 1 ready image; newest first."""
    return (
        Study.objects.filter(
            order__patient_id=study.order.patient_id,
            order__created_at__lt=study.order.created_at,
        )
        .exclude(order__status=OrderStatusEnum.CANCELLED.value)
        .annotate(ready_count=Count("instances", filter=READY_FILTER))
        .filter(ready_count__gte=1)
        .select_related("order")
        .order_by("-order__created_at", "id")
    )


def getStudyQueryset():
    return Study.objects.select_related("order__patient", "comparison_study__order")


def getComparisonSummary(study):
    prior = study.comparison_study
    if prior is None:
        return None
    return {
        "id": prior.pk,
        "exam_date": getExamDate(prior.order),
        "accession_number": prior.order.accession_number,
        "ready_count": Instance.objects.filter(
            study=prior,
            status=InstanceStatusEnum.READY.value,
            deleted_at__isnull=True,
        ).count(),
    }


def getStudyOverviewData(study) -> dict:
    """
    StudyOverviewSerializer input. study comes from getStudyQueryset(). A fixed
    number of queries however many series or instances (one instance scan).
    """
    rows = (
        Instance.objects.filter(study=study, deleted_at__isnull=True)
        .order_by("sort_key", "created_at", "id")
        .values_list("series_id", "status", "id")
    )
    counts: dict = defaultdict(Counter)
    ready_ids: dict = defaultdict(list)
    for series_id, instance_status, instance_id in rows:
        counts[series_id][instance_status] += 1
        if instance_status == InstanceStatusEnum.READY.value:
            ready_ids[series_id].append(instance_id)

    series_data = []
    tagged = {}
    for position, series in enumerate(getOrderedSeries(study), start=1):
        ready = ready_ids[series.pk]
        if series.slot:
            tagged[series.slot] = series.pk
        series_data.append(
            {
                "id": series.pk,
                "series_instance_uid": series.series_instance_uid,
                "description": series.description,
                "modality": series.modality,
                "series_number": series.series_number,
                "slot": series.slot,
                "slot_label": SERIES_SLOT_LABELS.get(series.slot or ""),
                "display_order": position,
                "ready_count": counts[series.pk][InstanceStatusEnum.READY.value],
                "processing_count": counts[series.pk][
                    InstanceStatusEnum.PROCESSING.value
                ],
                "rejected_count": counts[series.pk][InstanceStatusEnum.REJECTED.value],
                "thumbnail_instance_id": ready[len(ready) // 2] if ready else None,
            }
        )

    order = study.order
    # app_exchange.utils imports this module; ageBand is the only way age is shown
    from app_exchange.utils import ageBand

    patient = order.patient
    return {
        "id": study.pk,
        "order_id": order.pk,
        "order_version": order.version,
        "order_status": order.status,
        "priority": order.priority,
        "accession_number": order.accession_number,
        "ris_number": order.ris_number,
        "procedure": order.procedure,
        "procedure_label": PROCEDURE_LABELS.get(order.procedure, order.procedure),
        "patient": {
            "id": patient.pk,
            "mrn": patient.mrn,
            "first_name": patient.first_name,
            "last_name": patient.last_name,
            "sex": patient.sex,
            "age_band": ageBand(patient.birth_date, getExamDate(order)),
        },
        "locked": study.locked_at is not None,
        "completed": study.completed_at is not None,
        "completed_at": study.completed_at,
        "comparison_study": getComparisonSummary(study),
        "series": series_data,
        "expected_series": [
            {"slot": slot, "label": label, "series_id": tagged.get(slot)}
            for slot, label in PROCEDURE_SERIES[order.procedure]
        ],
    }


def getOrderedSeries(study):
    """Viewer order: SeriesNumber (missing last), then upload order."""
    return study.series.order_by(
        F("series_number").asc(nulls_last=True), "display_order", "id"
    )


def getMissingExpectedLabels(study) -> list[str]:
    """Labels of the procedure's expected series that are untagged or have no ready
    image (StudyCompleteView blocks on these)."""
    filled = set(
        study.series.filter(slot__isnull=False)
        .annotate(ready_count=Count("instances", filter=READY_FILTER))
        .filter(ready_count__gte=1)
        .values_list("slot", flat=True)
    )
    return [
        label
        for slot, label in PROCEDURE_SERIES[study.order.procedure]
        if slot not in filled
    ]


# ------------------ annotations (docs/system-design-low-level.md §4.6) ------------------

GEOMETRY_MAX_BYTES = 64 * 1024
MEASUREMENT_MM_LIMIT = 10_000_000  # Annotation.measurement_mm is Decimal(9, 2)
POINTS_RANGE = {
    AnnotationKindEnum.POLYGON.value: (3, 200),
    AnnotationKindEnum.FREEHAND.value: (2, 2000),
}


def isNumber(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def isPointInImage(point, rows, columns) -> bool:
    """[x, y] with 0 <= x <= columns and 0 <= y <= rows."""
    return (
        isinstance(point, list)
        and len(point) == 2
        and all(isNumber(value) for value in point)
        and 0 <= point[0] <= columns
        and 0 <= point[1] <= rows
    )


def validateGeometry(kind, geometry, rows, columns) -> str | None:
    """Why `geometry` is invalid for `kind` on a rows x columns image, or None."""
    if not isinstance(geometry, dict):
        return "Must be an object."
    if len(json.dumps(geometry, separators=(",", ":"))) > GEOMETRY_MAX_BYTES:
        return "Too large (max 64 KB)."
    if not rows or not columns:
        return "The image size is unknown."
    outside = "Points must be inside the image."

    if kind in (AnnotationKindEnum.ARROW.value, AnnotationKindEnum.LINE.value):
        if set(geometry) != {"from", "to"}:
            return 'Expected {"from": [x, y], "to": [x, y]}.'
        if not all(isPointInImage(geometry[k], rows, columns) for k in ("from", "to")):
            return outside
        return None

    if kind == AnnotationKindEnum.CIRCLE.value:
        if set(geometry) != {"center", "radius"}:
            return 'Expected {"center": [x, y], "radius": r}.'
        if not isNumber(geometry["radius"]) or geometry["radius"] <= 0:
            return "radius must be greater than 0."
        if not isPointInImage(geometry["center"], rows, columns):
            return outside
        return None

    if kind == AnnotationKindEnum.RECT.value:
        if set(geometry) != {"x", "y", "w", "h"}:
            return 'Expected {"x", "y", "w", "h"}.'
        if not all(isNumber(geometry[k]) for k in ("x", "y", "w", "h")):
            return "x, y, w and h must be numbers."
        if geometry["w"] <= 0 or geometry["h"] <= 0:
            return "w and h must be greater than 0."
        corners = [
            [geometry["x"], geometry["y"]],
            [geometry["x"] + geometry["w"], geometry["y"] + geometry["h"]],
        ]
        if not all(isPointInImage(corner, rows, columns) for corner in corners):
            return outside
        return None

    if kind in POINTS_RANGE:
        low, high = POINTS_RANGE[kind]
        points = geometry.get("points")
        if set(geometry) != {"points"} or not isinstance(points, list):
            return 'Expected {"points": [[x, y], ...]}.'
        if not low <= len(points) <= high:
            return f"Needs {low} to {high} points."
        if not all(isPointInImage(point, rows, columns) for point in points):
            return outside
        return None

    return "Unknown kind."


def computeRulerMm(geometry, instance) -> Decimal | None:
    """Length of a line in mm (2 dp), or None when the image has no pixel spacing."""
    row_spacing = instance.pixel_spacing_row_mm
    col_spacing = instance.pixel_spacing_col_mm
    if row_spacing is None or col_spacing is None:
        return None
    dx = geometry["to"][0] - geometry["from"][0]
    dy = geometry["to"][1] - geometry["from"][1]
    length = math.hypot(dx * float(col_spacing), dy * float(row_spacing))
    if length >= MEASUREMENT_MM_LIMIT:  # implausible header spacing: show px instead
        return None
    return Decimal(str(length)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
