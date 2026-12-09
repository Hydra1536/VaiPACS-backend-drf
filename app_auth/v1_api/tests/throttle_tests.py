import copy

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.throttling import ScopedRateThrottle

SCOPES = ["login", "otp_send", "otp_verify"]


@pytest.fixture
def one_request_per_minute(monkeypatch):
    # ScopedRateThrottle copies the rates at import, so patch the class attribute
    monkeypatch.setattr(
        ScopedRateThrottle, "THROTTLE_RATES", {scope: "1/min" for scope in SCOPES}
    )


PUBLIC_ENDPOINTS = [
    ("app_auth:v1:login", "login"),
    ("app_auth:v1:reset-password-token", "otp_send"),
    ("app_auth:v1:reset-password", "otp_verify"),
    ("app_auth:v1:login-otp-verify", "otp_verify"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("url_name, scope", PUBLIC_ENDPOINTS)
def test_public_endpoint_is_throttled(
    api_client, one_request_per_minute, url_name, scope
):
    url = reverse(url_name)
    # invalid payloads: only the throttle matters here, no email is triggered
    first = api_client.post(url, {}, format="json")
    second = api_client.post(url, {}, format="json")
    assert first.status_code != status.HTTP_429_TOO_MANY_REQUESTS
    assert second.status_code == status.HTTP_429_TOO_MANY_REQUESTS


@pytest.mark.django_db
def test_unthrottled_endpoint_is_not_limited(api_client, one_request_per_minute):
    url = reverse("app_auth:v1:refresh-tokens")
    for _ in range(3):
        response = api_client.post(url, {}, format="json")
        assert response.status_code != status.HTTP_429_TOO_MANY_REQUESTS


def restFrameworkWith(**overrides):
    conf = copy.deepcopy(settings.REST_FRAMEWORK)
    conf.update(overrides)
    return conf


@pytest.mark.django_db
def test_spoofed_forwarded_for_is_ignored_without_proxies(
    api_client, one_request_per_minute
):
    url = reverse("app_auth:v1:login")
    with override_settings(REST_FRAMEWORK=restFrameworkWith(NUM_PROXIES=0)):
        api_client.post(url, {}, HTTP_X_FORWARDED_FOR="1.1.1.1")
        second = api_client.post(url, {}, HTTP_X_FORWARDED_FOR="2.2.2.2")
    assert second.status_code == status.HTTP_429_TOO_MANY_REQUESTS


@pytest.mark.django_db
def test_client_ip_taken_from_proxy_header_behind_one_proxy(
    api_client, one_request_per_minute
):
    url = reverse("app_auth:v1:login")
    with override_settings(REST_FRAMEWORK=restFrameworkWith(NUM_PROXIES=1)):
        first = api_client.post(url, {}, HTTP_X_FORWARDED_FOR="1.1.1.1")
        other_client = api_client.post(url, {}, HTTP_X_FORWARDED_FOR="2.2.2.2")
        same_client = api_client.post(url, {}, HTTP_X_FORWARDED_FOR="1.1.1.1")
    assert first.status_code != status.HTTP_429_TOO_MANY_REQUESTS
    assert other_client.status_code != status.HTTP_429_TOO_MANY_REQUESTS
    assert same_client.status_code == status.HTTP_429_TOO_MANY_REQUESTS
