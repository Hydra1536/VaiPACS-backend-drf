"""DICOM processing: processInstance (docs/system-design-low-level.md Â§4.3, Â§7).

Header values and file names are PHI-adjacent: logs carry instance ids and reason
codes only.
"""

import hashlib
import io
import logging
import math
import re
from decimal import Decimal

import numpy as np
import pydicom
import pydicom.config
from celery import shared_task
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.utils import timezone
from PIL import Image
from pydicom.dataelem import DataElement
from pydicom.uid import ExplicitVRLittleEndian, ImplicitVRLittleEndian, JPEGBaseline8Bit

from app_imaging.enums import BurnedInEnum, InstanceStatusEnum, RejectReasonEnum
from app_imaging.models import Instance
from app_imaging.utils import INT32_MAX, getStorageKey

logger = logging.getLogger(__name__)

UNCOMPRESSED_TRANSFER_SYNTAXES = {ImplicitVRLittleEndian, ExplicitVRLittleEndian}
SUPPORTED_TRANSFER_SYNTAXES = {*UNCOMPRESSED_TRANSFER_SYNTAXES, JPEGBaseline8Bit}
THUMBNAIL_SIZE = (128, 128)  # long edge 128 px
MAX_SPACING_MM = 10000  # Decimal(9, 5)
FRAME_UID_RE = re.compile(r"[0-9]+(\.[0-9]+)*")


class InstanceRejectedError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@shared_task(bind=True, time_limit=60, max_retries=1, ignore_result=True)
def processInstance(self, instance_id):
    """Celery entry point; 2 tries in all on storage I/O errors, then rejected.
    ignore_result: nothing reads it, the Instance row holds the outcome."""
    try:
        processInstanceNow(instance_id)
    except OSError as exc:
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=10)
        logger.error("processInstance storage I/O failed: instance=%s", instance_id)
        markRejected(instance_id, RejectReasonEnum.RENDER_FAILED.value)


def processInstanceNow(instance_id) -> str | None:
    """
    The task body; seed commands call it synchronously. Returns the final status
    ("ready" / "rejected"), or None when the instance is unknown or not processing.
    Storage I/O errors (OSError) propagate so the task can retry.
    """
    instance = (
        Instance.objects.select_related("series", "study__order__patient")
        .filter(pk=instance_id, status=InstanceStatusEnum.PROCESSING.value)
        .first()
    )
    if instance is None:
        return None
    with default_storage.open(instance.dicom_key, "rb") as stored:
        raw = stored.read()

    try:
        dataset = readDicomHeader(raw, instance)
        thumb_bytes = renderThumbnail(dataset)
        fields = readInstanceFields(dataset)
        dicom_bytes = rewriteHeader(dataset, instance)
    except InstanceRejectedError as rejected:
        return markRejected(instance.pk, rejected.reason)

    fields["sort_key"] = computeSortKey(dataset, fields["instance_number"], instance)
    # the rewritten file replaces the upload at the same key (no storage suffix);
    # if that save fails the original goes back, so no image is lost
    dicom_key = instance.dicom_key  # studies/<study>/<series>/<instance>.dcm
    default_storage.delete(dicom_key)
    try:
        # the returned name differs only if a parallel run of this task took the key
        dicom_key = default_storage.save(dicom_key, ContentFile(dicom_bytes))
    except Exception:
        default_storage.save(dicom_key, ContentFile(raw))
        raise
    thumb_target = getStorageKey(instance.series, instance.pk, "thumb.png")
    default_storage.delete(thumb_target)  # left by a retried run: keep the name
    thumb_key = default_storage.save(thumb_target, ContentFile(thumb_bytes))
    try:
        with transaction.atomic():
            updated = Instance.objects.filter(
                pk=instance.pk, status=InstanceStatusEnum.PROCESSING.value
            ).update(
                status=InstanceStatusEnum.READY.value,
                dicom_key=dicom_key,
                sha256=hashlib.sha256(dicom_bytes).hexdigest(),
                size_bytes=len(dicom_bytes),
                thumb_key=thumb_key,
                updated_at=timezone.now(),
                **fields,
            )
    except IntegrityError:  # a concurrent upload of the same image won the UID
        # the rejected row keeps its (rewritten) file at its key; no thumbnail
        default_storage.delete(thumb_key)
        return markRejected(instance.pk, RejectReasonEnum.DUPLICATE_INSTANCE.value)
    if not updated:  # finished by a parallel run, which wrote the same keys
        return None

    logger.info("processInstance ready: instance=%s", instance.pk)
    return InstanceStatusEnum.READY.value


def markRejected(instance_id, reason) -> str:
    Instance.objects.filter(
        pk=instance_id, status=InstanceStatusEnum.PROCESSING.value
    ).update(
        status=InstanceStatusEnum.REJECTED.value,
        reject_reason=reason,
        updated_at=timezone.now(),
    )
    logger.info("processInstance rejected: instance=%s reason=%s", instance_id, reason)
    return InstanceStatusEnum.REJECTED.value


def readDicomHeader(raw, instance):
    """Parse and run the accept checks of LLD Â§4.3 steps 2-5, in order."""
    try:
        dataset = pydicom.dcmread(io.BytesIO(raw))
        transfer_syntax = dataset.file_meta.TransferSyntaxUID
        sop_uid = str(dataset.SOPInstanceUID).strip()
    except Exception:
        raise InstanceRejectedError(RejectReasonEnum.INVALID_DICOM.value)
    if not sop_uid or len(sop_uid) > 64:
        raise InstanceRejectedError(RejectReasonEnum.INVALID_DICOM.value)
    if transfer_syntax not in SUPPORTED_TRANSFER_SYNTAXES:
        raise InstanceRejectedError(RejectReasonEnum.UNSUPPORTED_TRANSFER_SYNTAX.value)
    multiframe = (getInt(dataset, "NumberOfFrames") or 1) > 1
    if multiframe and transfer_syntax not in UNCOMPRESSED_TRANSFER_SYNTAXES:
        raise InstanceRejectedError(RejectReasonEnum.MULTIFRAME_NOT_SUPPORTED.value)

    if settings.DICOM_REQUIRE_PATIENT_MATCH:
        patient_id = str(dataset.get("PatientID", "") or "").strip()
        if patient_id.casefold() != instance.study.order.patient.mrn.strip().casefold():
            raise InstanceRejectedError(RejectReasonEnum.PATIENT_MISMATCH.value)
    # a duplicate SOPInstanceUID is caught by imaging_instance_sop_uniq (the import
    # checks it first; processInstanceNow turns a race into duplicate_instance)
    return dataset


def getFloat(dataset, keyword):
    """First value of a numeric tag as a finite float, or None."""
    value = dataset.get(keyword)
    if isinstance(value, pydicom.multival.MultiValue):
        value = value[0] if len(value) else None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def getInt(dataset, keyword):
    number = getFloat(dataset, keyword)
    return int(number) if number is not None and abs(number) <= INT32_MAX else None


def rewriteHeader(dataset, instance) -> bytes:
    """The file's bytes with the order's patient name, MRN, accession and the
    study's StudyInstanceUID (owner rule 2026-12-03). No value validation: a
    warning would log the PHI value, and the order's values are already checked."""
    order = instance.study.order
    patient = order.patient
    values = {
        "PatientName": ("PN", f"{patient.last_name}^{patient.first_name}"),
        "PatientID": ("LO", patient.mrn),
        "AccessionNumber": ("SH", order.accession_number),
    }
    if instance.study.study_instance_uid:
        values["StudyInstanceUID"] = ("UI", instance.study.study_instance_uid)
    buffer = io.BytesIO()
    try:
        for keyword, (vr, value) in values.items():
            dataset[keyword] = DataElement(
                keyword, vr, value, validation_mode=pydicom.config.IGNORE
            )
        dataset.save_as(buffer)
    except Exception:
        raise InstanceRejectedError(RejectReasonEnum.INVALID_DICOM.value)
    return buffer.getvalue()


def renderThumbnail(dataset) -> bytes:
    """128 px PNG bytes: rescale, window (tags, else min/max), MONOCHROME1 inverted.
    Pillow writes no text chunks, so the PNG carries no metadata."""
    try:
        pixels = dataset.pixel_array
    except Exception:
        raise InstanceRejectedError(RejectReasonEnum.RENDER_FAILED.value)
    if (getInt(dataset, "NumberOfFrames") or 1) > 1:
        pixels = pixels[0]  # multi-frame: the first frame (colour stays 3-D below)
    if pixels.ndim != 2:
        # shortcut: grayscale only; colour needs its own rendering path
        raise InstanceRejectedError(RejectReasonEnum.RENDER_FAILED.value)

    slope = getFloat(dataset, "RescaleSlope")
    intercept = getFloat(dataset, "RescaleIntercept")
    values = pixels.astype(np.float64) * (slope if slope else 1.0) + (intercept or 0.0)
    center = getFloat(dataset, "WindowCenter")
    width = getFloat(dataset, "WindowWidth")
    if center is not None and width is not None and width > 0:
        low, high = center - width / 2, center + width / 2
    else:
        low, high = float(values.min()), float(values.max())
    scaled = (values - low) / max(high - low, 1e-6) * 255.0
    image_data = np.clip(scaled, 0, 255).astype(np.uint8)
    if str(dataset.get("PhotometricInterpretation", "")).strip() == "MONOCHROME1":
        image_data = 255 - image_data

    thumbnail = Image.fromarray(image_data)
    thumbnail.thumbnail(THUMBNAIL_SIZE)
    return toPngBytes(thumbnail)


def toPngBytes(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def getSpacing(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0 < number < MAX_SPACING_MM:
        return None
    return Decimal(str(round(number, 5)))


def getFloats(dataset, keyword, count):
    """Exactly `count` finite floats of a multi-valued tag, or None."""
    try:
        value = dataset.get(keyword)  # a bad DS string raises here (lazy convert)
        if not isinstance(value, pydicom.multival.MultiValue) or len(value) != count:
            return None
        numbers = [float(number) for number in value]
    except (TypeError, ValueError):
        return None
    return numbers if all(math.isfinite(number) for number in numbers) else None


def readInstanceGeometry(dataset) -> dict:
    """Top-level ImagePositionPatient, ImageOrientationPatient (unit, orthogonal
    row and column cosines, 6 dp) and FrameOfReferenceUID. An invalid position or
    orientation nulls both; an invalid FoR UID is null."""
    position = getFloats(dataset, "ImagePositionPatient", 3)
    orientation = getFloats(dataset, "ImageOrientationPatient", 6)
    if orientation is not None:
        row, col = orientation[:3], orientation[3:]
        if (
            abs(math.hypot(*row) - 1) > 0.01
            or abs(math.hypot(*col) - 1) > 0.01
            or abs(sum(r * c for r, c in zip(row, col, strict=True))) > 0.01
        ):
            orientation = None
    if position is None or orientation is None:
        position = orientation = None
    else:
        orientation = [round(number, 6) for number in orientation]
    frame_uid = str(dataset.get("FrameOfReferenceUID", "") or "").strip()
    return {
        "image_position_patient": position,
        "image_orientation_patient": orientation,
        "frame_of_reference_uid": (
            frame_uid
            if len(frame_uid) <= 64 and FRAME_UID_RE.fullmatch(frame_uid)
            else None
        ),
    }


def readInstanceFields(dataset) -> dict:
    spacing = dataset.get("PixelSpacing")
    spacing = list(spacing) if isinstance(spacing, pydicom.multival.MultiValue) else []
    burned_in = str(dataset.get("BurnedInAnnotation", "") or "").strip().upper()
    window_width = getFloat(dataset, "WindowWidth")
    return {
        "sop_instance_uid": str(dataset.SOPInstanceUID).strip(),
        "instance_number": getInt(dataset, "InstanceNumber"),
        "rows": getInt(dataset, "Rows"),
        "columns": getInt(dataset, "Columns"),
        "number_of_frames": max(getInt(dataset, "NumberOfFrames") or 1, 1),
        "slice_location": getFloat(dataset, "SliceLocation"),
        "window_center": getFloat(dataset, "WindowCenter"),
        "window_width": window_width if window_width and window_width > 0 else None,
        "pixel_spacing_row_mm": getSpacing(spacing[0]) if len(spacing) == 2 else None,
        "pixel_spacing_col_mm": getSpacing(spacing[1]) if len(spacing) == 2 else None,
        "burned_in": {
            "YES": BurnedInEnum.YES.value,
            "NO": BurnedInEnum.NO.value,
        }.get(burned_in, BurnedInEnum.UNKNOWN.value),
        **readInstanceGeometry(dataset),
    }


def computeSortKey(dataset, instance_number, instance) -> int:
    """InstanceNumber, else round(SliceLocation * 100), else round(the
    ImagePositionPatient z * 100), else the upload order."""
    if instance_number is not None:
        return instance_number
    position = dataset.get("ImagePositionPatient")
    try:
        position_z = float(position[2]) if position is not None else None
    except (TypeError, ValueError, IndexError):
        position_z = None
    for location in (getFloat(dataset, "SliceLocation"), position_z):
        if (
            location is not None
            and math.isfinite(location)
            and abs(location * 100) <= INT32_MAX
        ):
            return round(location * 100)
    return (
        Instance.objects.filter(
            series_id=instance.series_id, created_at__lt=instance.created_at
        ).count()
        + 1
    )
