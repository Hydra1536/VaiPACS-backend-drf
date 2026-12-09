from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from drf_spectacular.generators import SchemaGenerator

from app_core import health
from utils_common.test_utils import assertSuccess

LIVE = health.LIVE_PATH
READY = health.READY_PATH


def test_live_needs_no_database(client):
    # no django_db mark: any query would raise
    assert assertSuccess(client.get(LIVE)) == {"status": "ok"}


@pytest.mark.django_db
def test_live_runs_no_queries(client):
    with CaptureQueriesContext(connection) as queries:
        client.get(LIVE)
    assert len(queries) == 0


@pytest.mark.django_db
def test_ready_ok(client):
    assert assertSuccess(client.get(READY)) == {"database": "ok", "cache": "ok"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "failing,expected",
    [
        ("checkDatabase", {"database": "fail", "cache": "ok"}),
        ("checkCache", {"database": "ok", "cache": "fail"}),
    ],
)
def test_ready_reports_failures_as_503(client, failing, expected):
    with mock.patch.object(health, failing, return_value=False):
        resp = client.get(READY)
    assert resp.status_code == 503
    # the error contract plus which component failed
    assert resp.json() == {
        "msg": "Service unavailable",
        "code": "service_unavailable",
        "data": expected,
    }


@pytest.mark.django_db
def test_ready_hides_error_details(client, caplog):
    with mock.patch.object(
        health.connection, "cursor", side_effect=RuntimeError("password=hunter2")
    ):
        resp = client.get(READY)
    assert resp.status_code == 503
    assert "hunter2" not in resp.content.decode()
    assert "database unavailable" in caplog.text


@pytest.mark.django_db
def test_cache_error_is_a_failure_not_a_crash(client):
    with mock.patch.object(health.cache, "set", side_effect=ConnectionError("down")):
        resp = client.get(READY)
    assert resp.status_code == 503 and resp.json()["data"]["cache"] == "fail"


@pytest.mark.django_db
def test_probes_skip_host_check_and_ssl_redirect(client, settings):
    settings.ALLOWED_HOSTS = ["api.example.com"]
    settings.SECURE_SSL_REDIRECT = True
    for path in (LIVE, READY):
        assert client.get(path, HTTP_HOST="127.0.0.1:8000").status_code == 200


@pytest.mark.django_db
def test_other_requests_pass_through(client):
    assert client.post(READY).status_code == 404  # only GET is a probe
    assert client.get(LIVE + "/").status_code == 404  # exact paths only


def test_not_in_api_schema():
    paths = SchemaGenerator().get_schema(request=None, public=True)["paths"]
    assert not any(path.startswith("/health") for path in paths)
