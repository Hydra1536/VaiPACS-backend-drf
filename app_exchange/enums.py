from app_conf.enum_conf import AppBaseEnum
from app_ris.enums import ProcedureEnum


# fixed list, no free text (docs/system-design-low-level.md §1.2; PRD §11 Q-a)
class RiskFactorEnum(AppBaseEnum):
    HYPERTENSION = "hypertension"
    DIABETES = "diabetes"
    ATRIAL_FIBRILLATION = "atrial_fibrillation"
    SMOKING = "smoking"
    DYSLIPIDAEMIA = "dyslipidaemia"
    PRIOR_STROKE_TIA = "prior_stroke_tia"
    ANTICOAGULANT_USE = "anticoagulant_use"


# as the export form shows them (frontend components/export/clinical-info-form.tsx)
RISK_FACTOR_LABELS = {
    RiskFactorEnum.HYPERTENSION.value: "Hypertension",
    RiskFactorEnum.DIABETES.value: "Diabetes",
    RiskFactorEnum.ATRIAL_FIBRILLATION.value: "Atrial fibrillation",
    RiskFactorEnum.SMOKING.value: "Smoking",
    RiskFactorEnum.DYSLIPIDAEMIA.value: "Dyslipidaemia",
    RiskFactorEnum.PRIOR_STROKE_TIA.value: "Prior stroke or TIA",
    RiskFactorEnum.ANTICOAGULANT_USE.value: "Anticoagulant use",
}


# HL7 OBR-25 / OBX-11: F final, C correction (a re-send after an addendum)
class ResultStatusEnum(AppBaseEnum):
    FINAL = "F"
    CORRECTED = "C"


# keep in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["Hl7StatusEnum"]
class Hl7StatusEnum(AppBaseEnum):
    PENDING = "pending"
    SENT = "sent"
    ACKED = "acked"
    FAILED = "failed"


class ExportPartEnum(AppBaseEnum):
    CURRENT = "current"
    COMPARISON = "comparison"


# OBR-4 universal service id per procedure: (code, label), sent as <code>^<label>^L
HL7_PROCEDURES = {
    ProcedureEnum.MRI_BRAIN_STROKE.value: ("MRBRAIN", "MRI Brain stroke protocol"),
    ProcedureEnum.MRI_BRAIN_ROUTINE.value: ("MRBRAINR", "MRI Brain routine"),
    ProcedureEnum.CT_HEAD.value: ("CTHEAD", "CT Head"),
    ProcedureEnum.XRAY_CHEST.value: ("XRCHEST", "Chest X-ray"),
    ProcedureEnum.MRI_SPINE.value: ("MRSPINE", "MRI Spine"),
}
