from app_conf.enum_conf import AppBaseEnum


class SexEnum(AppBaseEnum):
    MALE = "M"
    FEMALE = "F"
    OTHER = "O"
    UNKNOWN = "U"


# as the UI shows them (frontend src/lib/format.ts SEX_LABELS)
SEX_LABELS = {
    SexEnum.MALE.value: "Male",
    SexEnum.FEMALE.value: "Female",
    SexEnum.OTHER.value: "Other",
    SexEnum.UNKNOWN.value: "Unknown",
}


# seeded common procedures, no admin UI; series per procedure:
# app_imaging.enums.PROCEDURE_SERIES
class ProcedureEnum(AppBaseEnum):
    MRI_BRAIN_STROKE = "mri_brain_stroke"
    MRI_BRAIN_ROUTINE = "mri_brain_routine"
    CT_HEAD = "ct_head"
    XRAY_CHEST = "xray_chest"
    MRI_SPINE = "mri_spine"


PROCEDURE_LABELS = {
    ProcedureEnum.MRI_BRAIN_STROKE.value: "MRI Brain: stroke protocol",
    ProcedureEnum.MRI_BRAIN_ROUTINE.value: "MRI Brain: routine",
    ProcedureEnum.CT_HEAD.value: "CT Head",
    ProcedureEnum.XRAY_CHEST.value: "Chest X-ray",
    ProcedureEnum.MRI_SPINE.value: "MRI Spine",
}


class PriorityEnum(AppBaseEnum):
    ROUTINE = "routine"
    URGENT = "urgent"
    STAT = "stat"


# keep in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["OrderStatusEnum"]
class OrderStatusEnum(AppBaseEnum):
    SCHEDULED = "scheduled"
    IMAGES_UPLOADING = "images_uploading"
    READY_FOR_READ = "ready_for_read"
    REPORTED = "reported"
    DISPATCHED = "dispatched"
    CANCELLED = "cancelled"


# display names (Sectra wording); the values above never change
ORDER_STATUS_LABELS = {
    OrderStatusEnum.SCHEDULED.value: "Scheduled",
    OrderStatusEnum.IMAGES_UPLOADING.value: "Exam begun",
    OrderStatusEnum.READY_FOR_READ.value: "Ready to read",
    OrderStatusEnum.REPORTED.value: "Final",
    OrderStatusEnum.DISPATCHED.value: "Sent",
    OrderStatusEnum.CANCELLED.value: "Cancelled",
}
# the priority can change only while the order is open (PATCH orders/<id>)
PRIORITY_EDITABLE_STATUSES = (
    OrderStatusEnum.SCHEDULED.value,
    OrderStatusEnum.IMAGES_UPLOADING.value,
    OrderStatusEnum.READY_FOR_READ.value,
)
