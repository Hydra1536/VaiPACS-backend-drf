import re
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.core.management import call_command
from django import urls
from drf_spectacular.generators import SchemaGenerator

from app_imaging.enums import UnmatchedReasonEnum
from app_ris.enums import OrderStatusEnum
from utils_common.base_views import AdminBaseAPIView


@pytest.fixture(scope="module")
def schema():
    return SchemaGenerator().get_schema(request=None, public=True)


def responseSchema(schema, path, method, code):
    response = schema["paths"][path][method]["responses"][code]
    return response["content"]["application/json"]["schema"]


def resolve(schema, ref_or_schema):
    ref = ref_or_schema.get("$ref")
    if ref:
        return schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    return ref_or_schema


def exampleValues(response):
    examples = response["content"]["application/json"].get("examples", {})
    return [example["value"] for example in examples.values()]


def test_schema_is_valid_and_has_no_warnings(tmp_path):
    # raises on any generator warning or OpenAPI validation error
    call_command(
        "spectacular",
        "--validate",
        "--fail-on-warn",
        "--file",
        str(tmp_path / "schema.yaml"),
    )


COMMITTED_SCHEMA = Path(settings.BASE_DIR) / "openapi" / "schema.yaml"
REGENERATE_CMD = "poetry run python manage.py spectacular --file openapi/schema.yaml"


def test_committed_schema_is_up_to_date(tmp_path):
    generated = tmp_path / "schema.yaml"
    call_command("spectacular", "--file", str(generated))

    def contract(path):
        schema = yaml.safe_load(path.read_text(encoding="utf-8"))
        schema.pop("info")  # title/description come from env; not part of the contract
        return schema

    assert contract(generated) == contract(COMMITTED_SCHEMA), (
        f"openapi/schema.yaml is stale: run `{REGENERATE_CMD}` and commit it"
    )


def test_enum_overrides_match_enums():
    override = settings.SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]
    assert override["OrderStatusEnum"] == OrderStatusEnum.getValues()
    assert override["UnmatchedReasonEnum"] == UnmatchedReasonEnum.getValues()


def test_users_list_documents_pagination_and_optional_params(schema):
    body = resolve(schema, responseSchema(schema, "/app-admin/v1/users", "get", "200"))
    assert {"count", "next", "previous", "results"} <= set(body["properties"])

    params = {
        p["name"]: p
        for p in schema["paths"]["/app-admin/v1/users"]["get"]["parameters"]
    }
    assert {"search", "page", "page_size"} <= set(params)
    assert not any(
        params[name].get("required") for name in ("search", "page", "page_size")
    )


@pytest.mark.parametrize("method", ["get", "delete"])
def test_user_detail_documents_404(schema, method):
    assert "404" in schema["paths"]["/app-admin/v1/users/{id}"][method]["responses"]


def test_worklist_documents_pagination_and_counts(schema):
    body = resolve(
        schema, responseSchema(schema, "/ris/v1/admin/worklist", "get", "200")
    )
    assert set(body["properties"]) == PAGINATED | {"counts"}


@pytest.mark.parametrize("path", ["/auth/v1/login", "/auth/v1/login-otp-verify"])
def test_login_documents_msg_and_login_result(schema, path):
    body = resolve(schema, responseSchema(schema, path, "post", "200"))
    assert set(body["properties"]) == {"msg", "data"}
    data = resolve(schema, body["properties"]["data"])
    assert {"status", "access_token", "platform"} <= set(data["properties"])


def test_wrong_password_errors_are_not_documented_as_401(schema):
    for path, method in [
        ("/auth/v1/change-password", "put"),
    ]:
        responses = schema["paths"][path][method]["responses"]
        assert "422" in responses
        # the remaining 401 is only the shared "not logged in" one
        assert [value["code"] for value in exampleValues(responses["401"])] == [
            "not_authenticated"
        ]


PUBLIC_OPERATIONS = [
    ("/auth/v1/login", "post"),
    ("/auth/v1/login-otp-verify", "post"),
    ("/auth/v1/refresh-tokens", "post"),
    ("/auth/v1/reset-password-token", "post"),
    ("/auth/v1/reset-password", "post"),
]


@pytest.mark.parametrize("path,method", PUBLIC_OPERATIONS)
def test_public_operations_need_no_auth(schema, path, method):
    security = schema["paths"][path][method].get("security", [])
    assert all(requirement == {} for requirement in security)


def test_admin_operations_need_jwt(schema):
    operation = schema["paths"]["/app-admin/v1/users"]["get"]
    assert operation["security"] == [{"jwtAuth": []}]


# ------------------ admin operations document their required permissions ------------------


def resolveDocumentedPath(path):
    """The view of a documented path; {id} is an int or a UUID depending on the URL;
    every other path param ({slug}, {token}, {n}) is str or int, so "1" fits."""
    for id_value in ("1", "00000000-0000-0000-0000-000000000000"):
        concrete = re.sub(r"\{\w+\}", "1", path.replace("{id}", id_value))
        try:
            return urls.resolve(concrete)
        except urls.Resolver404:
            continue
    raise AssertionError(f"can't resolve {path}")


def test_admin_operations_document_required_permissions(schema):
    documented = 0
    for path, operations in schema["paths"].items():
        view_class = resolveDocumentedPath(path).func.view_class
        for method, operation in operations.items():
            if method == "parameters":
                continue
            perms = getattr(view_class, "required_perms", {}).get(method.upper())
            if issubclass(view_class, AdminBaseAPIView):
                assert operation["x-required-permissions"] == perms, path
                assert "**Requires permission:**" in operation["description"], path
                documented += 1
            else:
                assert "x-required-permissions" not in operation, path
    assert documented >= 28


# ------------------ contract guard: every documented success follows api.md ------------------

ENVELOPE = {"msg", "data"}
PAGINATED = {"count", "next", "previous", "results"}
# the worklist: a page plus the quick-filter counts over every page
PAGINATED_WITH_COUNTS = PAGINATED | {"counts"}


def documentedSuccesses(schema):
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if method == "parameters":
                continue
            for code, response in operation["responses"].items():
                if code in ("200", "201"):
                    yield f"{method.upper()} {path} [{code}]", response


# image bytes (PNG thumbnails, DICOM files) and the HL7 ACK text (receiver inbox)
BINARY_MEDIA_TYPES = {"image/png", "application/dicom", "text/plain"}


def test_every_documented_success_is_envelope_or_paginated(schema):
    offenders = []
    for name, response in documentedSuccesses(schema):
        media_types = set(response.get("content", {}))
        if media_types and media_types <= BINARY_MEDIA_TYPES:
            continue
        content = response.get("content", {}).get("application/json", {})
        body = resolve(schema, content.get("schema", {}))
        properties = set(body.get("properties", {}))
        if properties not in (ENVELOPE, PAGINATED, PAGINATED_WITH_COUNTS):
            offenders.append(f"{name}: {sorted(properties) or body.get('type')}")
    assert offenders == [], "\n".join(offenders)


def test_no_inline_response_schemas(schema):
    # every JSON response is a named component, so codegen gives it a real type
    offenders = [
        f"{method.upper()} {path} [{code}]"
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
        if method != "parameters"
        for code, response in operation["responses"].items()
        if "$ref"
        not in response.get("content", {})
        .get("application/json", {})
        .get("schema", {"$ref": ""})
    ]
    assert offenders == [], "use a response serializer:\n" + "\n".join(offenders)
