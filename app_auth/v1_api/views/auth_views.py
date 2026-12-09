import logging

from rest_framework.views import APIView
from django.contrib.auth.hashers import check_password, make_password
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError
from app_conf.swagger_conf import extendSchema
from services.email_auth_services import (
    sendOTPLoginEmail,
    sendPasswordResetTokenEmail,
)
from app_auth.enums import LoginStatusEnum
from app_auth.models import User, UserTypeEnum
from app_auth.models_cache import (
    PasswordResetCache,
    UserMFAInfoCache,
)
from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit
from app_auth.utils import (
    INACTIVE_USER_SWAGGER_RESPONSE,
    INVALID_CREDENTIALS_SWAGGER_RESPONSE,
    INVALID_OTP_SWAGGER_RESPONSE,
    generateSecureRandomNumber,
    getInactiveUserResponse,
    getInvalidCredentialsResponse,
    getInvalidOTPResponse,
    getPasswordErrors,
    getUserDataForLogin,
    revokeAllRefreshTokens,
    auditLogin,
    auditLoginFailed,
)
from app_auth.v1_api.serializers import (
    LoginResultSerializer,
    LoginSerializer,
    ResetPasswordTokenViewSerializer,
    ResetPasswordViewSerializer,
    TokenPairSerializer,
)
from django.conf import settings
from rest_framework import serializers
from utils_common.response_utils import (
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import (
    MessageResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

INVALID_REFRESH_TOKEN_MSG = "Invalid or expired token"

logger = logging.getLogger(__name__)


class LoginView(APIView):
    throttle_scope = "login"
    authentication_classes = []
    permission_classes = []

    @extendSchema(
        summary="Login with email & password",
        description=(
            "Authenticate a user.  \n"
            "- Returns access & refresh tokens immediately if MFA is not required.  \n"
            "- Otherwise sends a one-time password (OTP) and returns an OTP flow response."
        ),
        request=LoginSerializer,
        add_validation_errors=True,
        responses={
            401: INVALID_CREDENTIALS_SWAGGER_RESPONSE,
            403: INACTIVE_USER_SWAGGER_RESPONSE,
            200: getSwaggerSuccessResponseSerializer(LoginResultSerializer),
        },
    )
    def post(self, request):
        serializer = LoginSerializer(data=request.data)

        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        email = serializer.validated_data["email"].strip()
        password = serializer.validated_data["password"]

        # Authenticate the user

        user = User.objects.filter(email=email).first()
        if user is None:
            User().set_password(password)  # same hashing time as a real check
            auditLoginFailed(request, "invalid_credentials", email=email)
            return getInvalidCredentialsResponse()

        # Google-only accounts get the same response as a wrong password
        if not user.check_password(password) or user.social_auth_name:
            auditLoginFailed(request, "invalid_credentials", user=user)
            return getInvalidCredentialsResponse()

        if not user.is_active:
            auditLoginFailed(request, "account_inactive", user=user)
            return getInactiveUserResponse()

        user_mfa_cache = UserMFAInfoCache(user)
        is_admin = False
        if user.user_type == UserTypeEnum.ADMIN.value:
            is_admin = True

        if (
            not settings.MFA_ENABLE
            or (is_admin and not settings.ADMIN_MFA_ENABLE)
            or not user_mfa_cache.needMFA()
        ):
            user_data = getUserDataForLogin(user, msg="User logged in successfully")
            data = {
                "status": LoginStatusEnum.SUCCESS.value,
                "access_token": user_data["access_token"],
                "refresh_token": user_data["refresh_token"],
                "user_type": user_data["user_type"],
                "email_verified": user_data["email_verified"],
            }

            auditLogin(request, user, "password")
            return getSuccessResponse("User logged in successfully", data)

        # 2FA starts here
        token = str(generateSecureRandomNumber(100000, 999999))
        expire_time = 300
        user_mfa_cache.setToken(token, expire_time=expire_time)

        # Context data for the email
        context = {
            "first_name": user.first_name,
            "otp": token,
            "expire_time": 300,  # Time in seconds
        }

        # Call the function to send the email
        sendOTPLoginEmail.delay(
            subject="Your OTP for Login",
            template_name="emails/otp_login.html",
            context=context,
            recipient_list=[user.email],
        )
        data = {
            "status": LoginStatusEnum.OTP.value,
            "platform": "email",
            "phone": user.phone,
            "email": user.email,
        }
        recordAudit(
            request,
            audit_actions.USER_LOGIN_OTP_SENT,
            category=AuditCategory.AUTH,
            actor=user,
            changes={"platform": data["platform"]},
        )
        return getSuccessResponse("OTP sent", data)


class LogoutView(APIView):
    class LogoutSerializer(serializers.Serializer):
        refresh_token = serializers.CharField(required=True)

    @extendSchema(
        summary="Logout by blacklisting refresh token",
        description=(
            "Invalidate the given JWT refresh token by adding it to the blacklist. "
            "This effectively logs the user out."
        ),
        request=LogoutSerializer,
        add_400_common_errors=False,
        # 422 covers a missing and an invalid or expired refresh_token
        add_validation_errors=True,
        add_server_errors=True,
        responses={200: MessageResponseSerializer},
    )
    def post(self, request):

        v = self.LogoutSerializer(data=request.data)
        if not v.is_valid():
            return getValidationErrorResponse(v.errors)

        refresh_token = v.data.get("refresh_token", None)
        try:
            # Blacklist the refresh token using Simple JWT
            token = RefreshToken(refresh_token)
            token.blacklist()
        except TokenError:  # invalid, expired or already blacklisted
            return getValidationErrorResponse(
                {"refresh_token": [INVALID_REFRESH_TOKEN_MSG]}
            )
        recordAudit(request, audit_actions.USER_LOGOUT, category=AuditCategory.AUTH)
        return getSuccessResponse("Logout success")


class RefreshTokenView(APIView):
    authentication_classes = []
    permission_classes = []

    class RefreshTokenValidatorSerializer(serializers.Serializer):
        refresh_token = serializers.CharField(required=True)

    @extendSchema(
        summary="Refresh JWT tokens",
        description=(
            "Accepts a valid refresh token and returns a new access token "
            "and refresh token. If the provided token is missing or invalid, "
            "returns a 422 with an appropriate error message."
        ),
        request=RefreshTokenValidatorSerializer,
        add_400_common_errors=False,
        add_validation_errors=True,
        responses={200: getSwaggerSuccessResponseSerializer(TokenPairSerializer)},
    )
    def post(self, request):
        v = self.RefreshTokenValidatorSerializer(data=request.data)
        if not v.is_valid():
            return getValidationErrorResponse(v.errors)
        refresh_token = v.data.get("refresh_token", None)
        try:
            # verifies signature, expiry and the blacklist
            token = RefreshToken(refresh_token)
        except TokenError:
            return getValidationErrorResponse(
                {"refresh_token": [INVALID_REFRESH_TOKEN_MSG]}
            )
        new_tokens = {
            "access_token": str(token.access_token),
            "refresh_token": str(token),
        }
        return getSuccessResponse("Tokens refreshed", new_tokens)


class ResetPasswordTokenView(APIView):
    throttle_scope = "otp_send"
    authentication_classes = []
    permission_classes = []

    @extendSchema(
        summary="Request password reset OTP",
        description=(
            "Given an email, generate a one-time password reset code, cache it for 5 minutes, "
            "and email it if the account exists. The response is the same either way, "
            "so it can't be used to discover accounts."
        ),
        request=ResetPasswordTokenViewSerializer,
        add_400_common_errors=False,
        add_validation_errors=True,  # include 422 for serializer errors
        add_server_errors=True,  # include generic 500
        responses={200: MessageResponseSerializer},
    )
    def post(self, request):

        # Validate request data
        serializer = ResetPasswordTokenViewSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        email = serializer.validated_data["email"]
        user = User.objects.filter(email=email).first()
        # the same response whether or not the account exists
        response = getSuccessResponse(
            "If an account exists for this email, a password reset code has been sent"
        )
        if not user:
            recordAudit(
                request,
                audit_actions.USER_PASSWORD_RESET_REQUESTED,
                category=AuditCategory.AUTH,
                status=AuditStatus.FAILED,
                actor_email=email,
                changes={"reason": "unknown_email"},
            )
            return response

        # Generate token and set it in cache
        expire_time = 300  # 300 seconds (5 minutes)
        token = str(generateSecureRandomNumber(100000, 999999))
        PasswordResetCache(email).setToken(token, expire_time=expire_time)

        # Prepare email content
        context = {
            "first_name": user.first_name,
            "otp": token,
            "expire_time": 300,  # Time in seconds
        }

        # Call the function to send the email
        sendPasswordResetTokenEmail.delay(
            subject="OTP for Password Reset",
            template_name="emails/reset_pass.html",
            context=context,
            recipient_list=[user.email],
        )
        recordAudit(
            request,
            audit_actions.USER_PASSWORD_RESET_REQUESTED,
            category=AuditCategory.AUTH,
            actor=user,
        )
        return response


class ResetPasswordView(APIView):
    throttle_scope = "otp_verify"
    authentication_classes = []
    permission_classes = []

    # constant msg to make it easier to be consistent with actual return and swagger doc
    succ1_msg = "Password changed successfully"

    @extendSchema(
        summary="Reset user password via token",
        description=(
            "Validate a one-time reset token and, if valid, update the user's password. "
            "Removes the token from cache and logs the user out on every device. "
            "Unknown email, wrong code and expired code get one response. "
            "Weak passwords get 422."
        ),
        request=ResetPasswordViewSerializer,
        add_400_common_errors=False,
        add_validation_errors=True,
        add_server_errors=True,
        responses={
            200: MessageResponseSerializer,
            404: INVALID_OTP_SWAGGER_RESPONSE,
        },
    )
    def post(self, request):
        # Validate request data
        serializer = ResetPasswordViewSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        email = serializer.validated_data["email"]
        token = serializer.validated_data["token"]
        new_password = serializer.validated_data["password"]

        reset_cache = PasswordResetCache(email)
        user = User.objects.filter(email=email).first()
        if user is None or not reset_cache.validateToken(token):
            recordAudit(
                request,
                audit_actions.USER_PASSWORD_RESET,
                category=AuditCategory.AUTH,
                status=AuditStatus.FAILED,
                actor=user,
                actor_email="" if user is not None else email,
                changes={"reason": "invalid_otp"},
            )
            return getInvalidOTPResponse()

        # checked after the code, so the code stays valid for a retry with a stronger password
        password_errors = getPasswordErrors(new_password, user)
        if password_errors:
            return getValidationErrorResponse({"password": password_errors})

        user.password = make_password(new_password)
        user.save()

        reset_cache.deleteCache()
        revokeAllRefreshTokens(user)
        recordAudit(
            request,
            audit_actions.USER_PASSWORD_RESET,
            category=AuditCategory.AUTH,
            actor=user,
        )
        return getSuccessResponse(self.succ1_msg)


class ChangePasswordView(APIView):
    class ChangePasswordRequestSerializer(serializers.Serializer):
        old_password = serializers.CharField(required=True)
        password = serializers.CharField(required=True)

    succ1_msg = "Password changed successfully"
    err1_msg = "Invalid old password"

    @extendSchema(
        summary="Change user password",
        description=(
            "Update the authenticated user's password given their current password "
            "and a new password. Logs out every other device (all refresh tokens are "
            "revoked) and returns new tokens for this one. Weak passwords get 422."
        ),
        request=ChangePasswordRequestSerializer,
        add_400_common_errors=False,
        add_validation_errors=True,
        add_server_errors=False,
        # a wrong old_password is a 422 field error, not a 401 (which clients
        # treat as an expired session)
        responses={200: getSwaggerSuccessResponseSerializer(TokenPairSerializer)},
    )
    def put(self, request):
        serializer = self.ChangePasswordRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        old_password = serializer.validated_data["old_password"]
        new_password = serializer.validated_data["password"]

        if not check_password(old_password, request.user.password):
            recordAudit(
                request,
                audit_actions.USER_PASSWORD_CHANGE,
                category=AuditCategory.AUTH,
                status=AuditStatus.FAILED,
                changes={"reason": "wrong_password"},
            )
            return getValidationErrorResponse({"old_password": [self.err1_msg]})

        password_errors = getPasswordErrors(new_password, request.user)
        if password_errors:
            return getValidationErrorResponse({"password": password_errors})

        request.user.password = make_password(new_password)
        request.user.save()

        # log out every device, then keep this one logged in with fresh tokens
        revokeAllRefreshTokens(request.user)
        recordAudit(
            request, audit_actions.USER_PASSWORD_CHANGE, category=AuditCategory.AUTH
        )
        user_data = getUserDataForLogin(request.user, msg=self.succ1_msg)
        tokens = {
            "access_token": user_data["access_token"],
            "refresh_token": user_data["refresh_token"],
        }
        return getSuccessResponse(self.succ1_msg, tokens)
