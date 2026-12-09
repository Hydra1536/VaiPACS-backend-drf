"""Builders for the response contract (docs/agents/api.md).

200/201  {"msg": "...", "data": {...} | [...] | null}
422      {"msg": "Validation failed", "errors": {"<field>": ["..."]}}
4xx/5xx  {"msg": "...", "code": "<snake_case_code>"}
"""

from rest_framework import status
from rest_framework.response import Response

VALIDATION_FAILED_MSG = "Validation failed"
NOT_FOUND_MSG = "Not found"


def getSuccessBody(msg, data=None):
    return {"msg": msg, "data": data}


def getErrorBody(msg, code):
    return {"msg": msg, "code": code}


def getValidationErrorBody(errors, msg=VALIDATION_FAILED_MSG):
    return {"msg": msg, "errors": errors}


def getSuccessResponse(msg, data=None, status_code=status.HTTP_200_OK):
    return Response(getSuccessBody(msg, data), status=status_code)


def getErrorResponse(msg, code, status_code):
    return Response(getErrorBody(msg, code), status=status_code)


def getNotFoundResponse(msg=NOT_FOUND_MSG):
    return getErrorResponse(msg, "not_found", status.HTTP_404_NOT_FOUND)


def getValidationErrorResponse(errors, msg=VALIDATION_FAILED_MSG):
    return Response(
        getValidationErrorBody(errors, msg),
        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
    )
