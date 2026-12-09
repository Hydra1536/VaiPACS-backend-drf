"""Assertions for the response contract (docs/agents/api.md), used by app tests."""


def getBody(resp):
    return resp.json()


def assertSuccess(resp, status_code=200):
    """{"msg": str, "data": ...}; returns data."""
    assert resp.status_code == status_code, resp.content
    body = getBody(resp)
    assert set(body) == {"msg", "data"}, body
    assert isinstance(body["msg"], str) and body["msg"]
    return body["data"]


def assertPaginated(resp, status_code=200, extra_keys=()):
    """{"count", "next", "previous", "results"} plus exactly `extra_keys` (the
    worklist adds "counts"); returns results."""
    assert resp.status_code == status_code, resp.content
    body = getBody(resp)
    assert set(body) == {"count", "next", "previous", "results", *extra_keys}, body
    return body["results"]


def assertError(resp, status_code, code):
    """{"msg": str, "code": code}; returns msg."""
    assert resp.status_code == status_code, resp.content
    body = getBody(resp)
    assert set(body) == {"msg", "code"}, body
    assert body["code"] == code, body
    assert isinstance(body["msg"], str) and body["msg"]
    return body["msg"]


def assertValidationError(resp, *fields):
    """422 {"msg", "errors": {field: [str, ...]}}; returns errors."""
    assert resp.status_code == 422, resp.content
    body = getBody(resp)
    assert set(body) == {"msg", "errors"}, body
    assert body["msg"] == "Validation failed"
    for field in fields:
        assert field in body["errors"], body
        assert isinstance(body["errors"][field], list), body
        assert all(isinstance(m, str) for m in body["errors"][field]), body
    return body["errors"]
