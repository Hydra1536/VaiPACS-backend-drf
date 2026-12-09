from app_conf.enum_conf import AppBaseEnum


# the manifest's series part: current study, or the comparison study
class ReceiverPartEnum(AppBaseEnum):
    CURRENT = "current"
    COMPARISON = "comparison"
