import json
import logging

import pytest
from django.test import RequestFactory, override_settings
from django.urls import reverse

from app_conf.middlewares import GlobalExceptionHandlerMiddleware


# ------------------ unhandled errors are logged ------------------


def test_unhandled_error_is_logged_and_returns_500(caplog, settings):
    settings.DEBUG = False
    middleware = GlobalExceptionHandlerMiddleware(get_response=lambda request: None)
    request = RequestFactory().get("/some/path")
    with caplog.at_level(logging.ERROR, logger="app_conf.middlewares"):
        try:
            raise ValueError("boom")
        except ValueError as e:
            response = middleware.process_exception(request, e)

    assert response.status_code == 500
    assert json.loads(response.content) == {
        "msg": "something went wrong",
        "code": "server_error",
    }
    record = caplog.records[-1]
    assert "Unhandled error on GET /some/path" in record.getMessage()
    # (updated 2026-12-05) class name + frames, never the message or a traceback
    message = record.getMessage()
    assert "ValueError" in message
    assert "tests.py" in message
    assert "boom" not in message
    assert "boom" not in caplog.text
    assert record.exc_info is None


def test_unhandled_error_message_is_logged_only_in_debug(caplog, settings):
    # (updated 2026-12-05) dev runs on synthetic data, so the message helps debugging
    settings.DEBUG = True
    middleware = GlobalExceptionHandlerMiddleware(get_response=lambda request: None)
    request = RequestFactory().get("/some/path")
    with caplog.at_level(logging.ERROR, logger="app_conf.middlewares"):
        try:
            raise KeyError("indication")
        except KeyError as e:
            response = middleware.process_exception(request, e)

    assert response.status_code == 500
    message = caplog.records[-1].getMessage()
    assert "builtins.KeyError ('indication') at " in message
    assert "tests.py" in message
    assert caplog.records[-1].exc_info is None


# ------------------ CORS ------------------

# any public URL: CORS headers come on every response (here a 405 for GET)
PUBLIC_URL = reverse("app_auth:v1:login")


@pytest.mark.django_db
@override_settings(
    CORS_ALLOW_ALL_ORIGINS=False, CORS_ALLOWED_ORIGINS=["https://app.example.com"]
)
def test_cors_allowed_origin_gets_header(api_client):
    resp = api_client.get(PUBLIC_URL, HTTP_ORIGIN="https://app.example.com")
    assert resp["Access-Control-Allow-Origin"] == "https://app.example.com"


@pytest.mark.django_db
@override_settings(
    CORS_ALLOW_ALL_ORIGINS=False, CORS_ALLOWED_ORIGINS=["https://app.example.com"]
)
def test_cors_other_origin_gets_no_header(api_client):
    resp = api_client.get(PUBLIC_URL, HTTP_ORIGIN="https://evil.example.com")
    assert "Access-Control-Allow-Origin" not in resp


def test_cors_middleware_runs_before_common_middleware(settings):
    middleware = settings.MIDDLEWARE
    assert middleware.index("corsheaders.middleware.CorsMiddleware") < middleware.index(
        "django.middleware.common.CommonMiddleware"
    )


# ------------------ logging config ------------------


def test_logging_is_console_only_with_root_logger(settings):
    assert set(settings.LOGGING["handlers"]) == {"console"}
    assert settings.LOGGING["root"]["handlers"] == ["console"]
