import secrets

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit
from app_auth.models import User
from rest_framework import status
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError

from utils_common.response_utils import getErrorResponse
from app_conf.swagger_conf import getSwaggerErrorResponse

INACTIVE_USER_MSG = "This account is inactive"
INACTIVE_USER_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "Account is inactive", INACTIVE_USER_MSG, "account_inactive"
)


INVALID_CREDENTIALS_MSG = "Invalid email or password"
INVALID_CREDENTIALS_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "Unknown email, wrong password or Google-only account (one response)",
    INVALID_CREDENTIALS_MSG,
    "invalid_credentials",
)
INVALID_OTP_MSG = "Invalid or expired code"
INVALID_OTP_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "Unknown email, wrong code or expired code (one response)",
    INVALID_OTP_MSG,
    "invalid_otp",
)


def getInvalidCredentialsResponse():
    # one response for every login failure so it can't reveal that an account exists
    return getErrorResponse(
        INVALID_CREDENTIALS_MSG, "invalid_credentials", status.HTTP_401_UNAUTHORIZED
    )


def getInvalidOTPResponse():
    return getErrorResponse(INVALID_OTP_MSG, "invalid_otp", status.HTTP_404_NOT_FOUND)


def getPasswordErrors(password, user):
    """Runs AUTH_PASSWORD_VALIDATORS; returns a list of messages, empty when valid."""
    try:
        validate_password(password, user)
    except DjangoValidationError as e:
        return list(e.messages)
    return []


def revokeAllRefreshTokens(user):
    """Blacklists every outstanding refresh token of the user (all devices)."""
    for outstanding_token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=outstanding_token)


def getInactiveUserResponse():
    # call only after credentials are verified, so it can't reveal that an account exists
    return getErrorResponse(
        INACTIVE_USER_MSG, "account_inactive", status.HTTP_403_FORBIDDEN
    )


def generateSecureRandomNumber(start, end):
    return secrets.SystemRandom().randint(start, end)


def getUserDataForLogin(user: User, msg: str = "User logged in successfully"):
    # Check additional fields (if they exist in the User model)
    email_verified = 1 if user.email_verified_at else 0
    user_type = user.user_type

    # Generate JWT tokens
    refresh = RefreshToken.for_user(user)
    access_token = str(refresh.access_token)  # type: ignore[attr-defined]  # stubs type for_user() as Token
    refresh_token = str(refresh)

    data = {
        "msg": msg,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "user_type": user_type,
        "email_verified": email_verified,
    }

    return data


# ------------------ audit (docs/agents/security.md) ------------------


def auditLogin(request, user, method):
    recordAudit(
        request,
        audit_actions.USER_LOGIN,
        category=AuditCategory.AUTH,
        actor=user,
        changes={"method": method},
    )


def auditLoginFailed(request, reason, *, user=None, email="", method="password"):
    """actor = the account if it exists, else the attempted email."""
    recordAudit(
        request,
        audit_actions.USER_LOGIN,
        category=AuditCategory.AUTH,
        status=AuditStatus.FAILED,
        actor=user,
        actor_email="" if user is not None else email,
        changes={"method": method, "reason": reason},
    )
