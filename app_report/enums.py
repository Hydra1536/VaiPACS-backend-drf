from app_conf.enum_conf import AppBaseEnum


# keep in sync with SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]["ReportStatusEnum"]
class ReportStatusEnum(AppBaseEnum):
    DRAFT = "draft"
    SIGNED = "signed"
    AMENDED = "amended"
