from app_conf.enum_conf import AppBaseEnum
from app_ris.enums import ProcedureEnum


# the stroke protocol's slots; member order is its display order
# (docs/system-design-low-level.md §1.2)
class SeriesSlotEnum(AppBaseEnum):
    STROKE = "stroke"
    CONTRAST = "contrast"
    HEMORRHAGE = "hemorrhage"
    COMPARISON = "comparison"
    EDEMA = "edema"
    VESSELS = "vessels"


# Each procedure's series as (slot key, label), in display order. A key shared by
# two procedures has one label. Keep in sync with ENUM_NAME_OVERRIDES["SlotEnum"].
PROCEDURE_SERIES = {
    ProcedureEnum.MRI_BRAIN_STROKE.value: [
        (SeriesSlotEnum.STROKE.value, "AX DWI and ADC"),
        (SeriesSlotEnum.CONTRAST.value, "AX/SAG/COR 3D C / CUBE"),
        (SeriesSlotEnum.HEMORRHAGE.value, "AX SWAN"),
        (SeriesSlotEnum.COMPARISON.value, "AX T1 basic"),
        (SeriesSlotEnum.EDEMA.value, "AX T2 Flair"),
        (SeriesSlotEnum.VESSELS.value, "AX T2"),
    ],
    ProcedureEnum.MRI_BRAIN_ROUTINE.value: [
        ("ax_t1", "AX T1"),
        ("ax_t2", "AX T2"),
        ("ax_flair", "AX T2 FLAIR"),
        ("ax_dwi", "AX DWI and ADC"),
    ],
    ProcedureEnum.CT_HEAD.value: [
        ("ax_brain", "AX brain window"),
        ("ax_bone", "AX bone window"),
        ("cor_recon", "COR reconstruction"),
        ("sag_recon", "SAG reconstruction"),
    ],
    ProcedureEnum.XRAY_CHEST.value: [
        ("pa", "PA view"),
        ("lateral", "Lateral view"),
    ],
    ProcedureEnum.MRI_SPINE.value: [
        ("sag_t1", "SAG T1"),
        ("sag_t2", "SAG T2"),
        ("sag_stir", "SAG STIR"),
        ("ax_t2", "AX T2"),
    ],
}

# The optional series of each full protocol (SeriesDescription), after the expected
# ones: 10-15 series per case in total. They have no slot; the import never tags them.
PROCEDURE_EXTRA_SERIES = {
    ProcedureEnum.MRI_BRAIN_STROKE.value: [
        "Localizer",
        "SAG T1",
        "COR T2",
        "AX DWI b0",
        "ADC map",
        "TOF MRA 3D",
        "MRA MIP",
        "AX T1 post-contrast",
    ],
    ProcedureEnum.MRI_BRAIN_ROUTINE.value: [
        "Localizer",
        "SAG T1",
        "COR T2",
        "AX SWI",
        "AX T1 post-contrast",
        "SAG T1 post-contrast",
        "COR T1 post-contrast",
    ],
    ProcedureEnum.CT_HEAD.value: [
        "Scout",
        "AX soft tissue",
        "AX thin bone",
        "AX CTA",
        "CTA MIP",
        "3D volume rendering",
    ],
    ProcedureEnum.XRAY_CHEST.value: [
        "AP supine",
        "Left lateral decubitus",
        "Right lateral decubitus",
        "Apical lordotic",
        "Left anterior oblique",
        "Right anterior oblique",
        "PA expiration",
        "PA inspiration",
    ],
    ProcedureEnum.MRI_SPINE.value: [
        "Localizer",
        "AX T1",
        "COR STIR",
        "SAG T2 fat-sat",
        "SAG T1 post-contrast",
        "AX T1 post-contrast",
    ],
}

# every procedure's slot keys -> label; SERIES_SLOTS are Series.slot's choices
SERIES_SLOT_LABELS = {
    slot: label for series in PROCEDURE_SERIES.values() for slot, label in series
}
SERIES_SLOTS = list(SERIES_SLOT_LABELS)


# keep in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["InstanceStatusEnum"]
class InstanceStatusEnum(AppBaseEnum):
    PROCESSING = "processing"
    READY = "ready"
    REJECTED = "rejected"


class BurnedInEnum(AppBaseEnum):
    """DICOM (0028,0301) Burned In Annotation; "yes" images can never be sent out."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


# processInstance reject reasons (docs/system-design-low-level.md §4.3, §5)
class RejectReasonEnum(AppBaseEnum):
    INVALID_DICOM = "invalid_dicom"
    UNSUPPORTED_TRANSFER_SYNTAX = "unsupported_transfer_syntax"
    MULTIFRAME_NOT_SUPPORTED = "multiframe_not_supported"
    PATIENT_MISMATCH = "patient_mismatch"
    DUPLICATE_INSTANCE = "duplicate_instance"
    RENDER_FAILED = "render_failed"


# why an imported file went to the Mismatch worklist (UnmatchedStudy.reason); keep
# in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["UnmatchedReasonEnum"]
class UnmatchedReasonEnum(AppBaseEnum):
    NO_ORDER = "no_order"  # no order has the header's AccessionNumber
    PATIENT_MISMATCH = "patient_mismatch"  # header PatientID != the order's MRN
    ORDER_CLOSED = "order_closed"  # the order is cancelled or its report signed


UNMATCHED_REASON_LABELS = {
    UnmatchedReasonEnum.NO_ORDER.value: "No order",
    UnmatchedReasonEnum.PATIENT_MISMATCH.value: "Patient mismatch",
    UnmatchedReasonEnum.ORDER_CLOSED.value: "Order closed",
}


# keep in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["AnnotationKindEnum"]
class AnnotationKindEnum(AppBaseEnum):
    ARROW = "arrow"
    CIRCLE = "circle"
    RECT = "rect"
    POLYGON = "polygon"
    LINE = "line"  # the ruler: measurement_mm is computed for this kind only
    FREEHAND = "freehand"


# the fixed 4-colour overlay palette (yellow, cyan, green, magenta: readable on
# greyscale MRI); keep in sync with ENUM_NAME_OVERRIDES["AnnotationColorEnum"]
ANNOTATION_COLORS = ["#FFD60A", "#00E5FF", "#32D74B", "#FF2D95"]
