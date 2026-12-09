"""Turns DRF and Django errors into the response contract (docs/agents/api.md).

Wired in settings as REST_FRAMEWORK["EXCEPTION_HANDLER"]; the two JSON views are
Django's handler404 / handler500 in app_core/urls.py.
"""

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, JsonResponse
from rest_framework import status
from rest_framework import exceptions
from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.views import exception_handler

from utils_common.exception_utils import UnprocessableEntityError
from utils_common.response_utils import (
    getErrorBody,
    getValidationErrorBody,
)

NOT_FOUND_MSG = "Not found"
SERVER_ERROR_MSG = "something went wrong"


def customExceptionHandler(exc, context):
    # DRF's handler converts Django's Http404/PermissionDenied and sets headers
    # such as WWW-Authenticate and Retry-After; only the body is rewritten here
    response = exception_handler(exc, context)
    if response is None:
        return None  # not an API error: the 500 middleware handles it

    # DRF converted these for the response but passes us the Django originals
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    if isinstance(exc, ValidationError):
        response.status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
        response.data = getValidationErrorBody(getFieldErrors(exc.detail))
    elif isinstance(exc, UnprocessableEntityError) and isinstance(exc.detail, dict):
        errors = exc.detail.get("errors", exc.detail)
        response.data = getValidationErrorBody(getFieldErrors(errors))
    else:
        msg, code = getMessageAndCode(exc)
        response.data = getErrorBody(msg, code)
    return response


def getFieldErrors(detail):
    if isinstance(detail, dict):
        return detail
    if isinstance(detail, list):
        return {"non_field_errors": detail}
    return {"non_field_errors": [detail]}


def getMessageAndCode(exc):
    detail = exc.detail
    default_code = getattr(exc, "default_code", "error")
    if isinstance(detail, ErrorDetail):
        return str(detail), detail.code or default_code
    if isinstance(detail, dict):
        # e.g. simplejwt: {"detail": "...", "code": "token_not_valid", "messages": [...]}
        msg = detail.get("detail") or detail.get("msg")
        if msg is None:
            msg = next((v for v in detail.values() if isinstance(v, str)), None)
        return str(msg or exc.default_detail), str(detail.get("code") or default_code)
    if isinstance(detail, list) and detail:
        return str(detail[0]), default_code
    return str(exc.default_detail), default_code


def jsonNotFoundView(request, exception=None):
    return JsonResponse(
        getErrorBody(NOT_FOUND_MSG, "not_found"), status=status.HTTP_404_NOT_FOUND
    )


def jsonServerErrorView(request):
    return JsonResponse(
        getErrorBody(SERVER_ERROR_MSG, "server_error"),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
