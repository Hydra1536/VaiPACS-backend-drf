from django.urls import reverse
import pytest
from unittest.mock import patch
from django.core.cache import cache
from rest_framework import status

from utils_common.test_utils import assertSuccess, assertValidationError
from django.contrib.auth.hashers import check_password

RESET_PASSWORD_TOKEN_URL = reverse("app_auth:v1:reset-password-token")
RESET_PASSWORD_URL = reverse("app_auth:v1:reset-password")
CHANGE_PASSWORD_URL = reverse("app_auth:v1:change-password")
TOKEN_KEY_PREFIX = "password_reset"


# ------------------ ResetPasswordTokenView Tests ------------------


@pytest.mark.django_db
@patch("app_auth.v1_api.views.auth_views.sendPasswordResetTokenEmail.delay")
@patch(
    "app_auth.v1_api.views.auth_views.generateSecureRandomNumber", return_value=123456
)
def test_reset_password_token_success(
    mock_generate, mock_email, api_client, login_user
):
    user, _ = login_user()
    response = api_client.post(RESET_PASSWORD_TOKEN_URL, {"email": user.email})

    assert assertSuccess(response, status.HTTP_200_OK) is None
    assert (
        response.data["msg"]
        == "If an account exists for this email, a password reset code has been sent"
    )
    mock_generate.assert_called_once()
    mock_email.assert_called_once()

    # Check token in cache
    token_key = f"{TOKEN_KEY_PREFIX}:{user.email}"
    assert cache.get(token_key) == "123456"


@pytest.mark.django_db
@patch("app_auth.v1_api.views.auth_views.sendPasswordResetTokenEmail.delay")
def test_reset_password_token_user_not_found(mock_email, api_client):
    # same response as for a real account, but nothing is sent or stored
    response = api_client.post(
        RESET_PASSWORD_TOKEN_URL, {"email": "missing@example.com"}
    )
    assert assertSuccess(response, status.HTTP_200_OK) is None
    assert (
        response.data["msg"]
        == "If an account exists for this email, a password reset code has been sent"
    )
    mock_email.assert_not_called()
    assert cache.get(f"{TOKEN_KEY_PREFIX}:missing@example.com") is None


@pytest.mark.django_db
def test_reset_password_token_invalid_payload(api_client):
    response = api_client.post(RESET_PASSWORD_TOKEN_URL, {"email": ""})
    assertValidationError(response)


# ------------------ ResetPasswordView Tests ------------------


@pytest.mark.django_db
def test_reset_password_success(api_client, login_user):
    user, _ = login_user()
    token = "123456"
    new_password = "newsecurepassword"
    token_key = f"{TOKEN_KEY_PREFIX}:{user.email}"
    cache.set(token_key, token, timeout=300)

    payload = {"email": user.email, "token": token, "password": new_password}

    response = api_client.post(RESET_PASSWORD_URL, payload)
    assert assertSuccess(response, status.HTTP_200_OK) is None
    assert response.data["msg"] == "Password changed successfully"

    user.refresh_from_db()
    assert check_password(new_password, user.password) is True
    assert cache.get(token_key) is None  # Token should be removed


@pytest.mark.django_db
def test_reset_password_invalid_token(api_client, login_user):
    user, _ = login_user()
    cache.set(f"{TOKEN_KEY_PREFIX}:{user.email}", "111111")

    response = api_client.post(
        RESET_PASSWORD_URL,
        {"email": user.email, "token": "wrongtoken", "password": "irrelevant"},
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.data == {"msg": "Invalid or expired code", "code": "invalid_otp"}


# @override_settings(CACHES={
#     'default': {
#         'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
#         'LOCATION': 'isolated-test-cache'
#     }
# })
@pytest.mark.django_db
def test_reset_password_token_not_found(api_client, login_user):
    user, _ = login_user()
    response = api_client.post(
        RESET_PASSWORD_URL,
        {"email": user.email, "token": "123456", "password": "irrelevant"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.data == {"msg": "Invalid or expired code", "code": "invalid_otp"}


@pytest.mark.django_db
def test_reset_password_user_not_found(api_client):
    cache.set("password_reset:notfound@example.com", "123456", timeout=300)
    response = api_client.post(
        RESET_PASSWORD_URL,
        {"email": "notfound@example.com", "token": "123456", "password": "irrelevant"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.data == {"msg": "Invalid or expired code", "code": "invalid_otp"}


@pytest.mark.django_db
def test_reset_password_invalid_payload(api_client):
    response = api_client.post(
        RESET_PASSWORD_URL, {"email": "", "token": "", "password": ""}
    )
    assertValidationError(response)


# ------------------ ChangePasswordView Tests ------------------


@pytest.mark.django_db
def test_change_password_success(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    old_password = "testpass123"
    new_password = "updatedpass456"

    response = client.put(
        CHANGE_PASSWORD_URL,
        {"old_password": old_password, "password": new_password},
        format="json",
    )

    data = assertSuccess(response, status.HTTP_200_OK)
    assert set(data) == {"access_token", "refresh_token"}
    assert response.data["msg"] == "Password changed successfully"

    user.refresh_from_db()
    assert check_password(new_password, user.password)


@pytest.mark.django_db
def test_change_password_wrong_old_password(create_user_and_client_for_test_case):
    user, client, _ = create_user_and_client_for_test_case()

    response = client.put(
        CHANGE_PASSWORD_URL, {"old_password": "wrongpass", "password": "newpass"}
    )

    errors = assertValidationError(response, "old_password")
    assert errors["old_password"] == ["Invalid old password"]
