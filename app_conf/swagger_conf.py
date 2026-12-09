from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)
from rest_framework import serializers


class ErrorResponseSerializer(serializers.Serializer):
    """{msg, code}: every non-validation error (docs/agents/api.md)."""

    msg = serializers.CharField()
    code = serializers.CharField()


class ValidationErrorResponseSerializer(serializers.Serializer):
    """422 {msg, errors}: field name -> list of messages."""

    msg = serializers.CharField()
    # docs only: the metaclass moves declared fields out, so Serializer.errors still works
    errors = serializers.DictField(  # type: ignore[assignment]
        child=serializers.ListField(child=serializers.CharField())
    )


def getSwaggerErrorResponse(description, msg, code):
    """Documents a {msg, code} error (docs/agents/api.md)."""
    return OpenApiResponse(
        response=ErrorResponseSerializer,
        description=description,
        examples=[
            OpenApiExample(code, value={"msg": msg, "code": code}, response_only=True)
        ],
    )


def getSwaggerErrorsResponse(description, *msg_code_pairs):
    """Documents one status code that can return several {msg, code} errors."""
    return OpenApiResponse(
        response=ErrorResponseSerializer,
        description=description,
        examples=[
            OpenApiExample(code, value={"msg": msg, "code": code}, response_only=True)
            for msg, code in msg_code_pairs
        ],
    )


def getSwaggerRedirectResponse(description):
    """Documents a 302 with no body; add REDIRECT_LOCATION_HEADER to parameters."""
    return OpenApiResponse(response=None, description=description)


REDIRECT_LOCATION_HEADER = OpenApiParameter(
    "Location",
    str,
    OpenApiParameter.HEADER,
    response=[302],
    description="Where the browser is sent, with the result in the query string",
)


def getSwaggerNotFoundResponse(msg="Not found"):
    return getSwaggerErrorResponse("Not found", msg, "not_found")


COMMON_ERROR_RESPONSES = {
    400: getSwaggerErrorResponse(
        "Bad request", "Malformed request body", "parse_error"
    ),
    404: getSwaggerErrorResponse("Not found", "Not found", "not_found"),
}

COMMON_AUTH_PERM_ERROR_RESPONSES = {
    401: getSwaggerErrorResponse(
        "Missing or invalid access token",
        "Authentication credentials were not provided.",
        "not_authenticated",
    ),
    403: getSwaggerErrorResponse(
        "Forbidden",
        "You do not have permission to perform this action.",
        "permission_denied",
    ),
}

VALIDATION_ERROR_RESPONSES = {
    422: OpenApiResponse(
        response=ValidationErrorResponseSerializer,
        description="Validation error",
        examples=[
            OpenApiExample(
                "validation_failed",
                value={
                    "msg": "Validation failed",
                    "errors": {"title": ["This field is required."]},
                },
                response_only=True,
            )
        ],
    )
}


COMMON_SERVER_ERROR_RESPONSES = {
    500: getSwaggerErrorResponse(
        "Internal server error", "something went wrong", "server_error"
    ),
}


def extendSchema(
    add_400_common_errors=True,
    add_auth_errors=True,
    add_validation_errors=False,
    add_server_errors=True,
    **kwargs,
):
    """
    Wraps drf-spectacular's extend_schema and injects common error responses
    (400/404, 401/403, 422, 500). Accepts all extend_schema arguments.
    """
    # Merge in common error responses
    common_errs = {}
    if add_400_common_errors:
        common_errs.update(COMMON_ERROR_RESPONSES)
    if add_validation_errors:
        common_errs.update(VALIDATION_ERROR_RESPONSES)
    if add_server_errors:
        common_errs.update(COMMON_SERVER_ERROR_RESPONSES)
    if add_auth_errors:
        common_errs.update(COMMON_AUTH_PERM_ERROR_RESPONSES)

    responses = kwargs.pop("responses", {})
    kwargs["responses"] = {**common_errs, **responses}

    return extend_schema(**kwargs)


class AppAutoSchema(AutoSchema):
    """
    Documents admin views' `required_perms` (utils_common/base_views.py) on each
    operation: a "Requires permission" line and `x-required-permissions`.
    """

    def get_operation(self, *args, **kwargs):
        operation = super().get_operation(*args, **kwargs)
        perms = getattr(self.view, "required_perms", {}).get(self.method)
        if operation is None or not perms:
            return operation
        names = ", ".join(f"`{perm}`" for perm in perms)
        line = f"**Requires permission:** {names} (superusers always pass)."
        description = operation.get("description")
        operation["description"] = f"{description}\n\n{line}" if description else line
        operation["x-required-permissions"] = list(perms)
        return operation
