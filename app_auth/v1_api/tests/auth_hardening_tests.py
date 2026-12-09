from unittest.mock import patch

import pytest
from django.contrib.auth.hashers import check_password
from django.test import override_settings
from django.urls import reverse
from rest_framework import status

from utils_common.test_utils import assertError, assertSuccess, assertValidationError

from app_auth.models import User
from app_auth.models_cache import OTPCache, PasswordResetCache, UserMFAInfoCache
from app_auth.utils import generateSecureRandomNumber

LOGIN_URL = reverse("app_auth:v1:login")
LOGIN_OTP_VERIFY_URL = reverse("app_auth:v1:login-otp-verify")
RESET_PASSWORD_URL = reverse("app_auth:v1:reset-password")
CHANGE_PASSWORD_URL = reverse("app_auth:v1:change-password")
REFRESH_URL = reverse("app_auth:v1:refresh-tokens")
STRONG_PASSWORD = "Str0ng-Passw0rd!"


# ------------------ secure randomness ------------------


def test_otp_generation_uses_secrets():
    with patch("app_auth.utils.secrets.SystemRandom") as system_random:
        system_random.return_value.randint.return_value = 424242
        assert generateSecureRandomNumber(100000, 999999) == 424242
    system_random.return_value.randint.assert_called_once_with(100000, 999999)


# ------------------ OTP attempt limit ------------------


class TestOTPCacheAttemptLimit:
    @pytest.fixture(autouse=True)
    def five_attempts(self, settings):
        settings.OTP_MAX_ATTEMPTS = 5

    def test_correct_code_is_accepted(self):
        otp = OTPCache("test_otp")
        otp.setToken("123456")
        assert otp.validateToken("123456") is True

    def test_code_deleted_after_max_wrong_guesses(self):
        otp = OTPCache("test_otp")
        otp.setToken("123456")
        for _ in range(5):
            assert otp.validateToken("000000") is False
        # even the right code fails now
        assert otp.validateToken("123456") is False
        assert otp.getTokenValue() is None

    def test_fewer_wrong_guesses_keep_the_code(self):
        otp = OTPCache("test_otp")
        otp.setToken("123456")
        for _ in range(4):
            otp.validateToken("000000")
        assert otp.validateToken("123456") is True

    def test_new_code_resets_the_counter(self):
        otp = OTPCache("test_otp")
        otp.setToken("123456")
        for _ in range(4):
            otp.validateToken("000000")
        otp.setToken("654321")
        for _ in range(4):
            otp.validateToken("000000")
        assert otp.validateToken("654321") is True

    def test_non_ascii_guess_is_rejected_not_crashing(self):
        otp = OTPCache("test_otp")
        otp.setToken("123456")
        assert otp.validateToken("١٢٣٤٥٦") is False


@pytest.mark.django_db
@override_settings(OTP_MAX_ATTEMPTS=5)
def test_login_otp_verify_locks_after_max_wrong_guesses(api_client, login_user):
    user, _ = login_user()
    UserMFAInfoCache(user).setToken("123456")
    for _ in range(5):
        resp = api_client.post(
            LOGIN_OTP_VERIFY_URL, {"email": user.email, "token": "000000"}
        )
        assert resp.status_code == status.HTTP_404_NOT_FOUND

    resp = api_client.post(
        LOGIN_OTP_VERIFY_URL, {"email": user.email, "token": "123456"}
    )
    assertError(resp, status.HTTP_404_NOT_FOUND, "invalid_otp")


# ------------------ no account enumeration ------------------


@pytest.mark.django_db
def test_unknown_user_still_hashes_the_password(api_client):
    with patch.object(User, "set_password", autospec=True) as set_password:
        resp = api_client.post(
            LOGIN_URL, {"email": "ghost@example.com", "password": "whatever"}
        )
    assert resp.status_code == status.HTTP_401_UNAUTHORIZED
    set_password.assert_called_once()


@pytest.mark.django_db
def test_unknown_user_wrong_password_and_google_only_look_the_same(
    api_client, login_user
):
    user, _ = login_user()
    google_user, google_password = login_user(
        {
            "email": "g@example.com",
            "username": "g@example.com",
            "social_auth_name": "google",
        }
    )
    responses = [
        api_client.post(LOGIN_URL, {"email": "ghost@example.com", "password": "x"}),
        api_client.post(LOGIN_URL, {"email": user.email, "password": "wrong"}),
        api_client.post(
            LOGIN_URL, {"email": google_user.email, "password": google_password}
        ),
    ]
    assert {r.status_code for r in responses} == {status.HTTP_401_UNAUTHORIZED}
    assert all(r.data == responses[0].data for r in responses)


# ------------------ password validators ------------------


@pytest.mark.django_db
def test_reset_rejects_weak_password_and_keeps_the_code(api_client, login_user):
    user, _ = login_user()
    PasswordResetCache(user.email).setToken("123456")

    resp = api_client.post(
        RESET_PASSWORD_URL,
        {"email": user.email, "token": "123456", "password": "password"},
    )
    assertValidationError(resp, "password")

    # the code still works for a retry with a strong password
    resp = api_client.post(
        RESET_PASSWORD_URL,
        {"email": user.email, "token": "123456", "password": STRONG_PASSWORD},
    )
    assert resp.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_change_password_rejects_weak_password(create_user_and_client_for_test_case):
    user, client, _ = create_user_and_client_for_test_case()
    resp = client.put(
        CHANGE_PASSWORD_URL,
        {"old_password": "testpass123", "password": "12345678"},
        format="json",
    )
    assertValidationError(resp, "password")
    user.refresh_from_db()
    assert check_password("testpass123", user.password)


@pytest.mark.django_db
def test_change_password_missing_field_does_not_lock_user_out(
    create_user_and_client_for_test_case,
):
    user, client, _ = create_user_and_client_for_test_case()
    resp = client.put(
        CHANGE_PASSWORD_URL, {"old_password": "testpass123"}, format="json"
    )
    assertValidationError(resp, "password")
    user.refresh_from_db()
    assert check_password("testpass123", user.password)


# ------------------ session revocation ------------------


@pytest.mark.django_db
def test_reset_password_revokes_existing_refresh_tokens(
    api_client, create_user_and_client_for_test_case
):
    user, _, tokens = create_user_and_client_for_test_case()
    PasswordResetCache(user.email).setToken("123456")

    resp = api_client.post(
        RESET_PASSWORD_URL,
        {"email": user.email, "token": "123456", "password": STRONG_PASSWORD},
    )
    assert resp.status_code == status.HTTP_200_OK

    refresh = api_client.post(REFRESH_URL, {"refresh_token": tokens["refresh"]})
    assertValidationError(refresh, "refresh_token")


@pytest.mark.django_db
def test_change_password_revokes_old_tokens_and_returns_new_ones(
    api_client, create_user_and_client_for_test_case
):
    user, client, tokens = create_user_and_client_for_test_case()
    resp = client.put(
        CHANGE_PASSWORD_URL,
        {"old_password": "testpass123", "password": STRONG_PASSWORD},
        format="json",
    )
    assert resp.status_code == status.HTTP_200_OK

    old_refresh = api_client.post(REFRESH_URL, {"refresh_token": tokens["refresh"]})
    assertValidationError(old_refresh, "refresh_token")

    new_refresh = api_client.post(
        REFRESH_URL, {"refresh_token": resp.data["data"]["refresh_token"]}
    )
    assertSuccess(new_refresh)
