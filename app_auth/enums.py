from app_conf.enum_conf import AppBaseEnum


class LoginStatusEnum(AppBaseEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    OTP = "otp"


class UserTypeEnum(AppBaseEnum):
    ADMIN = "admin"  # add more types of user/stakeholders as necessary
    NORM_USER = "norm_user"
