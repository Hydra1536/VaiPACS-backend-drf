import pytest
from django.urls import reverse
from rest_framework import status

from utils_common.test_utils import assertSuccess, assertValidationError
from app_auth.enums import UserTypeEnum


LOGIN_OTP_VERIFY_URL = reverse("app_auth:v1:login-otp-verify")

# ******************* LoginOTPVerifyView test start **********************


@pytest.mark.django_db
def test_missing_fields_returns_422(api_client):
    resp = api_client.post(LOGIN_OTP_VERIFY_URL, data={}, format="json")
    assertValidationError(resp)

    data = resp.json()
    # both fields are required
    assert "email" in data["errors"]
    assert "token" in data["errors"]


@pytest.mark.django_db
def test_invalid_email_format_returns_422(api_client):
    payload = {"email": "not-an-email", "token": "12345"}
    resp = api_client.post(LOGIN_OTP_VERIFY_URL, data=payload, format="json")
    assertValidationError(resp)

    data = resp.json()
    assert "email" in data["errors"]


@pytest.mark.django_db
def test_user_not_exist_returns_404(api_client):
    payload = {"email": "ghost@example.com", "token": "whatever"}
    resp = api_client.post(LOGIN_OTP_VERIFY_URL, data=payload, format="json")
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert resp.json() == {"msg": "Invalid or expired code", "code": "invalid_otp"}


@pytest.mark.django_db
def test_invalid_token_returns_404(monkeypatch, api_client, create_new_test_user):
    # create a real user
    user = create_new_test_user(
        user_kwargs={
            "email": "u@example.com",
            "username": "u@example.com",
            "password": "pw",
            "first_name": "X",
            "last_name": "Y",
            "user_type": UserTypeEnum.NORM_USER.value,
        }
    )

    # monkey-patch the cache class where the view imported it:
    # from app_auth.models_cache import UserMFAInfoCache
    class DummyCache:
        def __init__(self, u):
            pass

        def validateToken(self, tok):
            return False

    monkeypatch.setattr(
        "app_auth.v1_api.views.auth_verify_views.UserMFAInfoCache", DummyCache
    )

    payload = {"email": user.email, "token": "wrong-token"}
    resp = api_client.post(LOGIN_OTP_VERIFY_URL, data=payload, format="json")
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert resp.json() == {"msg": "Invalid or expired code", "code": "invalid_otp"}


@pytest.mark.django_db
def test_successful_login_returns_tokens_and_manages_cache(
    monkeypatch, api_client, create_new_test_user
):
    # create a user
    user = create_new_test_user(
        user_kwargs={
            "email": "ok@example.com",
            "username": "ok@example.com",
            "password": "pw",
            "first_name": "X",
            "last_name": "Y",
            "user_type": UserTypeEnum.NORM_USER.value,
        }
    )
    valid_token = "GOOD123"

    # capture the cache instance to assert calls later
    created = {}

    class DummyCache:
        def __init__(self, u):
            created["inst"] = self

        def validateToken(self, tok):
            return tok == valid_token

        def deleteTokenCache(self):
            self.deleted = True

        def setUserValue(self):
            self.flagged = True

        def needMFA(self):
            return False  # so the print() runs without error

    monkeypatch.setattr(
        "app_auth.v1_api.views.auth_verify_views.UserMFAInfoCache", DummyCache
    )

    payload = {"email": user.email, "token": valid_token}
    resp = api_client.post(LOGIN_OTP_VERIFY_URL, data=payload, format="json")
    data = assertSuccess(resp, status.HTTP_200_OK)
    assert resp.json()["msg"] == "User logged in successfully"
    assert data["status"] == "success"

    inst = created["inst"]
    assert getattr(inst, "deleted", False) is True
    assert getattr(inst, "flagged", False) is True


@pytest.mark.django_db
def test_inactive_user_with_valid_otp_gets_403(api_client, create_new_test_user):
    from app_auth.models_cache import UserMFAInfoCache

    user = create_new_test_user(user_kwargs={"is_active": False})
    UserMFAInfoCache(user).setToken("123456")

    resp = api_client.post(
        LOGIN_OTP_VERIFY_URL,
        data={"email": user.email, "token": "123456"},
        format="json",
    )

    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert resp.json() == {
        "msg": "This account is inactive",
        "code": "account_inactive",
    }


# ******************* LoginOTPVerifyView test end **********************
