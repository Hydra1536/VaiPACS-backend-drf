import pytest
from django.test import override_settings
from django.urls import reverse
from unittest.mock import patch
from app_auth.enums import LoginStatusEnum, UserTypeEnum
from django.conf import settings
from rest_framework import status

from utils_common.test_utils import assertSuccess, assertValidationError

LOGIN_URL = reverse("app_auth:v1:login")


@patch("app_auth.v1_api.views.auth_views.sendOTPLoginEmail.delay")
@patch("app_auth.v1_api.views.auth_views.UserMFAInfoCache.needMFA", return_value=True)
def test_login_success_as_non_admin_user(
    mock_need_mfa, mock_send_email, api_client, login_user
):
    user, password = login_user(user_kwargs={"user_type": UserTypeEnum.NORM_USER.value})
    res = api_client.post(
        LOGIN_URL, {"email": user.email, "password": password}, format="json"
    )

    if settings.MFA_ENABLE:
        data = assertSuccess(res, status.HTTP_200_OK)
        assert res.data["msg"] == "OTP sent"
        assert data["status"] == LoginStatusEnum.OTP.value
        mock_send_email.assert_called_once()
    else:
        data = assertSuccess(res, status.HTTP_200_OK)
        assert res.data["msg"] == "User logged in successfully"
        assert data["status"] == LoginStatusEnum.SUCCESS.value
        assert "access_token" in data
        assert "refresh_token" in data


@patch("app_auth.v1_api.views.auth_views.sendOTPLoginEmail.delay")
@patch("app_auth.v1_api.views.auth_views.UserMFAInfoCache.needMFA", return_value=True)
def test_login_success_as_long_password(
    mock_need_mfa, mock_send_email, api_client, login_user
):
    user, password = login_user(
        user_kwargs={"user_type": UserTypeEnum.NORM_USER.value},
        password="askdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjalskdjaslkdjaslkdjaslkdjaslkdjasdljsalkdjaskldjaslkdjaskldjaskldjaskldjaslkdjaskldjaslkdjaslkdjaslkdjaklsdjalsdjlaskdjalskdjaslkdjlaskdjaslkdjalskdjalksdjlaskdjasoiqwudljdlaskudlasndkasjdaundlkajdlkadjlaskjdualkdakdjaklsdjkaskdjasl;kdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjoqisduowucoqwiueoiqwunc qioweuqwoeuqweulksjdlkasjdlaskdjlaskdjlaskdjalskdjaslkjdlaskdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjaslkdjoqiuweokjfcaljlfpua;ioudo;ciwuoewuijrowieyrupcoiuro8oiwaeurc483eriouwoieyoiweurowiaeuroewiruoweiuroweiqurowieurweoiruewoiurweoiruewoiruweoiruewoiruewoiruewoiruweoiqruewoiru928374oiewjhkieydfcoiduroiweuroiweurweoiruweoiruweoiruewoiruewoiruweoiruweoiruweoiruweoiruew",
    )
    res = api_client.post(
        LOGIN_URL, {"email": user.email, "password": password}, format="json"
    )

    if settings.MFA_ENABLE:
        data = assertSuccess(res, status.HTTP_200_OK)
        assert res.data["msg"] == "OTP sent"
        assert data["status"] == LoginStatusEnum.OTP.value
        mock_send_email.assert_called_once()
    else:
        data = assertSuccess(res, status.HTTP_200_OK)
        assert res.data["msg"] == "User logged in successfully"
        assert data["status"] == LoginStatusEnum.SUCCESS.value
        assert "access_token" in data
        assert "refresh_token" in data


def test_login_invalid_password(api_client, login_user):
    user, _ = login_user()
    res = api_client.post(
        LOGIN_URL, {"email": user.email, "password": "wrongpassword"}, format="json"
    )

    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert res.data == {
        "msg": "Invalid email or password",
        "code": "invalid_credentials",
    }


def test_login_user_not_found(api_client, db):
    res = api_client.post(
        LOGIN_URL,
        {"email": "notfound@example.com", "password": "irrelevant"},
        format="json",
    )

    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert res.data == {
        "msg": "Invalid email or password",
        "code": "invalid_credentials",
    }


def test_login_social_auth_blocked(api_client, login_user):
    user, password = login_user(user_kwargs={"social_auth_name": "google"})
    res = api_client.post(
        LOGIN_URL, {"email": user.email, "password": password}, format="json"
    )

    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert res.data == {
        "msg": "Invalid email or password",
        "code": "invalid_credentials",
    }


def test_login_validation_error(api_client, db):
    res = api_client.post(LOGIN_URL, {"email": "", "password": ""}, format="json")

    assertValidationError(res)


# ********************* Admin MFA flag (Phase 1) START ****************************


@pytest.mark.parametrize(
    "mfa_enable, admin_mfa_enable, user_type, expects_otp",
    [
        (True, False, UserTypeEnum.ADMIN.value, False),  # default: admins exempt
        (True, True, UserTypeEnum.ADMIN.value, True),  # admin flag on
        (False, True, UserTypeEnum.ADMIN.value, False),  # global switch wins
        (True, False, UserTypeEnum.NORM_USER.value, True),  # users unaffected
        (True, True, UserTypeEnum.NORM_USER.value, True),
    ],
)
@patch("app_auth.v1_api.views.auth_views.sendOTPLoginEmail.delay")
@patch("app_auth.v1_api.views.auth_views.UserMFAInfoCache.needMFA", return_value=True)
def test_login_mfa_flags(
    mock_need_mfa,
    mock_send_email,
    api_client,
    login_user,
    mfa_enable,
    admin_mfa_enable,
    user_type,
    expects_otp,
):
    user, password = login_user(user_kwargs={"user_type": user_type})
    with override_settings(MFA_ENABLE=mfa_enable, ADMIN_MFA_ENABLE=admin_mfa_enable):
        res = api_client.post(
            LOGIN_URL, {"email": user.email, "password": password}, format="json"
        )

    data = assertSuccess(res, status.HTTP_200_OK)
    if expects_otp:
        assert data["status"] == LoginStatusEnum.OTP.value
        assert "access_token" not in data
        mock_send_email.assert_called_once()
    else:
        assert data["status"] == LoginStatusEnum.SUCCESS.value
        assert "access_token" in data
        mock_send_email.assert_not_called()


# ********************* Admin MFA flag (Phase 1) END ****************************

# ********************* Inactive users (Phase 1) START ****************************


@pytest.mark.parametrize("url", [LOGIN_URL])
@patch("app_auth.v1_api.views.auth_views.sendOTPLoginEmail.delay")
def test_inactive_user_cannot_login(mock_send_email, api_client, login_user, db, url):
    user, password = login_user({"is_active": False})
    res = api_client.post(url, {"email": user.email, "password": password})

    assert res.status_code == status.HTTP_403_FORBIDDEN
    assert res.data == {"msg": "This account is inactive", "code": "account_inactive"}
    assert "access_token" not in res.data
    mock_send_email.assert_not_called()


@pytest.mark.parametrize("url", [LOGIN_URL])
def test_inactive_user_with_wrong_password_gets_invalid_password(
    api_client, login_user, db, url
):
    # the inactive check runs only after the password is verified
    user, _ = login_user({"is_active": False})
    res = api_client.post(url, {"email": user.email, "password": "wrongpass"})
    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert res.data == {
        "msg": "Invalid email or password",
        "code": "invalid_credentials",
    }


# ********************* Inactive users (Phase 1) END ****************************
