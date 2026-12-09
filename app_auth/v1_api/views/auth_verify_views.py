from rest_framework import serializers
from rest_framework.views import APIView

from app_conf.swagger_conf import extendSchema
from app_auth.models import User
from app_auth.models_cache import UserMFAInfoCache
from app_auth.v1_api.serializers import LoginResultSerializer
from app_auth.utils import (
    INACTIVE_USER_SWAGGER_RESPONSE,
    INVALID_OTP_SWAGGER_RESPONSE,
    getInactiveUserResponse,
    getInvalidOTPResponse,
    getUserDataForLogin,
    auditLogin,
    auditLoginFailed,
)
from utils_common.response_utils import (
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import getSwaggerSuccessResponseSerializer


class LoginOTPVerifyView(APIView):
    throttle_scope = "otp_verify"
    authentication_classes = []
    permission_classes = []

    succ1_msg = "User logged in successfully"

    class LoginOTPVerifySerializer(serializers.Serializer):
        email = serializers.EmailField(
            required=True,
            error_messages={
                "required": "Email is required.",
                "invalid": "Enter a valid email address.",
            },
        )
        token = serializers.CharField(
            required=True, error_messages={"required": "Token is required."}
        )

    @extendSchema(
        summary="Verify login OTP and authenticate",
        description=(
            "Accepts a valid email and one-time password (OTP) token previously sent via email. "
            "If valid, logs the user in and returns JWT access & refresh tokens plus user metadata."
        ),
        request=LoginOTPVerifySerializer,
        add_400_common_errors=False,
        add_validation_errors=True,
        add_server_errors=True,
        responses={
            403: INACTIVE_USER_SWAGGER_RESPONSE,
            200: getSwaggerSuccessResponseSerializer(LoginResultSerializer),
            404: INVALID_OTP_SWAGGER_RESPONSE,
        },
    )
    def post(self, request):
        # serializer = EmailVerificationViewPostSerializer(data=request.data)

        serializer = self.LoginOTPVerifySerializer(data=request.data)

        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        # unknown email, wrong code and expired code get one response
        email = serializer.data["email"]
        user = User.objects.filter(email=email).first()
        if user is None:
            auditLoginFailed(request, "invalid_otp", email=email, method="otp")
            return getInvalidOTPResponse()

        user_mfa_cache = UserMFAInfoCache(user)
        if not user_mfa_cache.validateToken(serializer.data["token"]):
            auditLoginFailed(request, "invalid_otp", user=user, method="otp")
            return getInvalidOTPResponse()

        if not user.is_active:
            auditLoginFailed(request, "account_inactive", user=user, method="otp")
            return getInactiveUserResponse()

        user_data = getUserDataForLogin(user, msg=self.succ1_msg)
        data = {
            "status": "success",
            "access_token": user_data["access_token"],
            "refresh_token": user_data["refresh_token"],
            "user_type": user_data["user_type"],
            "email_verified": user_data["email_verified"],
        }

        user_mfa_cache.deleteTokenCache()
        user_mfa_cache.setUserValue()  # its currently using as flag to detect if user recently used otp
        auditLogin(request, user, "otp")
        return getSuccessResponse(user_data["msg"], data)
