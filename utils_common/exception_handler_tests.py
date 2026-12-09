import pytest
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from django.test import override_settings
from django.urls import path, reverse
from rest_framework import exceptions, status
from rest_framework.permissions import AllowAny
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken

from app_auth.enums import UserTypeEnum
from utils_common.exception_utils import UnprocessableEntityError
from utils_common.test_utils import assertError, assertValidationError

RAISE_URL = "/test-raise/"
CRASH_URL = "/test-crash/"


class RaiseView(APIView):
    """Raises whatever exception the test put on the class."""

    # default JWT auth stays on: without an authenticator DRF turns 401 into 403
    permission_classes = [AllowAny]
    error: Exception = Exception()

    def get(self, request):
        raise RaiseView.error


class CrashView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        raise RuntimeError("boom")


urlpatterns = [
    path("test-raise/", RaiseView.as_view()),
    path("test-crash/", CrashView.as_view()),
]


@pytest.fixture
def raise_client(api_client):
    def call(error):
        RaiseView.error = error
        with override_settings(ROOT_URLCONF=__name__):
            return api_client.get(RAISE_URL)

    return call


# ------------------ each exception → contract ------------------


@pytest.mark.parametrize(
    "error, status_code, code",
    [
        (exceptions.NotAuthenticated(), 401, "not_authenticated"),
        (exceptions.AuthenticationFailed(), 401, "authentication_failed"),
        (InvalidToken(), 401, "token_not_valid"),
        (exceptions.PermissionDenied(), 403, "permission_denied"),
        (exceptions.NotFound(), 404, "not_found"),
        (Http404(), 404, "not_found"),
        (DjangoPermissionDenied(), 403, "permission_denied"),
        (exceptions.MethodNotAllowed("GET"), 405, "method_not_allowed"),
        (exceptions.UnsupportedMediaType("text/plain"), 415, "unsupported_media_type"),
        (exceptions.Throttled(wait=30), 429, "throttled"),
        (exceptions.ParseError(), 400, "parse_error"),
        (
            exceptions.NotFound("Post not found", code="post_not_found"),
            404,
            "post_not_found",
        ),
        (UnprocessableEntityError("You can't do that."), 422, "unprocessable_entity"),
    ],
)
def test_exception_becomes_msg_and_code(raise_client, error, status_code, code):
    assertError(raise_client(error), status_code, code)


def test_custom_message_is_kept(raise_client):
    msg = assertError(
        raise_client(exceptions.NotFound("Post not found")), 404, "not_found"
    )
    assert msg == "Post not found"


def test_throttled_keeps_retry_after(raise_client):
    resp = raise_client(exceptions.Throttled(wait=30))
    assert resp["Retry-After"] == "30"


def test_validation_error_becomes_422_with_field_errors(raise_client):
    resp = raise_client(
        exceptions.ValidationError({"title": ["This field is required."]})
    )
    errors = assertValidationError(resp, "title")
    assert errors["title"] == ["This field is required."]


def test_validation_error_without_fields_goes_to_non_field_errors(raise_client):
    errors = assertValidationError(
        raise_client(exceptions.ValidationError("Bad combination")), "non_field_errors"
    )
    assert errors["non_field_errors"] == ["Bad combination"]


@pytest.mark.parametrize(
    "detail", [{"errors": {"name": ["Too long"]}}, {"name": ["Too long"]}]
)
def test_unprocessable_entity_with_dict_is_validation_shape(raise_client, detail):
    errors = assertValidationError(
        raise_client(UnprocessableEntityError(detail=detail)), "name"
    )
    assert errors["name"] == ["Too long"]


# ------------------ real requests ------------------


@pytest.mark.django_db
def test_no_token_is_401_not_authenticated(api_client):
    resp = api_client.get(reverse("app_auth:v1:user-basic-info"))
    assertError(resp, status.HTTP_401_UNAUTHORIZED, "not_authenticated")


@pytest.mark.django_db
def test_bad_token_is_401_token_not_valid(api_client):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")
    resp = api_client.get(reverse("app_auth:v1:user-basic-info"))
    assertError(resp, status.HTTP_401_UNAUTHORIZED, "token_not_valid")


@pytest.mark.django_db
def test_non_admin_is_403_permission_denied(create_user_and_client_for_test_case):
    _, client, _ = create_user_and_client_for_test_case(
        user_kwargs={"user_type": UserTypeEnum.NORM_USER.value}
    )
    resp = client.get(reverse("app_admin:v1:user-list"))
    assertError(resp, status.HTTP_403_FORBIDDEN, "permission_denied")


@pytest.mark.django_db
def test_wrong_method_is_405(api_client):
    resp = api_client.get(reverse("app_auth:v1:login"))
    assertError(resp, status.HTTP_405_METHOD_NOT_ALLOWED, "method_not_allowed")


@pytest.mark.django_db
def test_malformed_json_is_400_parse_error(api_client):
    resp = api_client.post(
        reverse("app_auth:v1:login"), "{not json", content_type="application/json"
    )
    assertError(resp, status.HTTP_400_BAD_REQUEST, "parse_error")


@pytest.mark.django_db
def test_over_the_limit_is_429_with_retry_after(api_client, monkeypatch):
    monkeypatch.setattr(ScopedRateThrottle, "THROTTLE_RATES", {"login": "1/min"})
    url = reverse("app_auth:v1:login")
    api_client.post(url, {}, format="json")
    resp = api_client.post(url, {}, format="json")
    assertError(resp, status.HTTP_429_TOO_MANY_REQUESTS, "throttled")
    assert "Retry-After" in resp


@pytest.mark.django_db
def test_unknown_url_is_json_404(api_client):
    resp = api_client.get("/this-url-does-not-exist")
    assertError(resp, status.HTTP_404_NOT_FOUND, "not_found")


@pytest.mark.django_db
def test_crash_is_500_server_error(api_client):
    with override_settings(ROOT_URLCONF=__name__):
        resp = api_client.get(CRASH_URL)
    assertError(resp, status.HTTP_500_INTERNAL_SERVER_ERROR, "server_error")
