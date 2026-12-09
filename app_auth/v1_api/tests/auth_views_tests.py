from django.urls import reverse
import pytest
from rest_framework import status

from utils_common.test_utils import assertSuccess, assertValidationError
from rest_framework_simplejwt.tokens import RefreshToken

LOGOUT_URL = reverse("app_auth:v1:logout")
REFRESH_URL = reverse("app_auth:v1:refresh-tokens")

# *************************** logout test cases start **************************


@pytest.mark.django_db
def test_logout_success(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    refresh = tokens["refresh"]

    response = client.post(LOGOUT_URL, {"refresh_token": str(refresh)})

    assert assertSuccess(response, status.HTTP_200_OK) is None
    assert response.data["msg"] == "Logout success"


def test_logout_missing_token(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    response = client.post(LOGOUT_URL, {})  # No refresh_token sent

    assertValidationError(response, "refresh_token")


def test_logout_invalid_token(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    response = client.post(LOGOUT_URL, {"refresh_token": "not-a-real-token"})

    errors = assertValidationError(response, "refresh_token")
    assert errors["refresh_token"] == ["Invalid or expired token"]


# *************************** logout test cases end **************************

# *************************** RefreshTokenView test cases start **************************


def test_refresh_token_success(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    refresh = RefreshToken.for_user(user)

    response = client.post(REFRESH_URL, {"refresh_token": str(refresh)})

    data = assertSuccess(response, status.HTTP_200_OK)
    assert set(data) == {"access_token", "refresh_token"}


def test_refresh_token_missing(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    response = client.post(REFRESH_URL, {})  # No refresh_token sent

    assertValidationError(response, "refresh_token")


def test_refresh_token_invalid(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case()
    response = client.post(REFRESH_URL, {"refresh_token": "invalidtokenvalue"})
    assertValidationError(response, "refresh_token")


# *************************** RefreshTokenView test cases end **************************


# *************************** 5d: refresh edge cases **************************


@pytest.mark.django_db
def test_refresh_with_blacklisted_token_is_422(create_user_and_client_for_test_case):
    _, client, tokens = create_user_and_client_for_test_case()
    RefreshToken(tokens["refresh"]).blacklist()
    response = client.post(REFRESH_URL, {"refresh_token": tokens["refresh"]})
    errors = assertValidationError(response, "refresh_token")
    assert errors["refresh_token"] == ["Invalid or expired token"]


@pytest.mark.django_db
def test_refresh_with_garbage_is_422_not_500(api_client):
    response = api_client.post(REFRESH_URL, {"refresh_token": "garbage"})
    assertValidationError(response, "refresh_token")
