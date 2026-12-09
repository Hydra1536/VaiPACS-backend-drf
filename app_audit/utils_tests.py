import logging
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import connection, transaction
from rest_framework.test import APIRequestFactory

from app_audit.models import AuditCategory, AuditLog, AuditStatus
from app_audit.utils import (
    REDACTED,
    getChanges,
    getClientIp,
    getSnapshot,
    recordAudit,
    redactSecrets,
)

factory = APIRequestFactory()


def makeRequest(user=None, **meta):
    request = factory.get("/", **meta)
    if user is not None:
        request.user = user
    return request


@pytest.fixture
def user(create_new_test_user):
    return create_new_test_user({"email": "actor@example.com", "username": "actor"})


# ------------------ recordAudit ------------------


@pytest.mark.django_db
def test_records_actor_target_and_request_details(user, create_new_test_user):
    target = create_new_test_user({"email": "target@example.com", "username": "t"})
    request = makeRequest(
        user, REMOTE_ADDR="203.0.113.7", HTTP_USER_AGENT="pytest-agent"
    )

    recordAudit(
        request,
        "user.update",
        category=AuditCategory.WRITE,
        target=target,
        changes={"first_name": ["Old", "New"]},
    )

    row = AuditLog.objects.get()
    assert row.action == "user.update"
    assert row.category == AuditCategory.WRITE
    assert row.status == AuditStatus.SUCCESS
    assert row.actor == user and row.actor_email == "actor@example.com"
    assert row.target_type == "app_auth.user"
    assert row.target_id == str(target.pk)
    assert row.target_repr == "target@example.com"
    assert row.changes == {"first_name": ["Old", "New"]}
    assert row.ip == "203.0.113.7"
    assert row.user_agent == "pytest-agent"


@pytest.mark.django_db
def test_anonymous_request_has_no_actor():
    recordAudit(makeRequest(AnonymousUser()), "user.login", category=AuditCategory.AUTH)
    row = AuditLog.objects.get()
    assert row.actor is None and row.actor_email == ""
    assert row.target_type == "" and row.changes is None


@pytest.mark.django_db
def test_explicit_actor_and_attempted_email(user):
    recordAudit(makeRequest(), "user.login", category=AuditCategory.AUTH, actor=user)
    recordAudit(
        makeRequest(),
        "user.login",
        category=AuditCategory.AUTH,
        status=AuditStatus.FAILED,
        actor_email="nobody@example.com",
    )
    failed, success = AuditLog.objects.all()  # newest first
    assert success.actor == user and success.actor_email == "actor@example.com"
    assert failed.actor is None and failed.actor_email == "nobody@example.com"
    assert failed.status == AuditStatus.FAILED


@pytest.mark.django_db
def test_user_agent_is_truncated():
    recordAudit(
        makeRequest(HTTP_USER_AGENT="x" * 2000), "a", category=AuditCategory.AUTH
    )
    assert len(AuditLog.objects.get().user_agent) == 512


@pytest.mark.django_db
def test_changes_are_redacted_before_storing(user):
    recordAudit(
        makeRequest(user),
        "user.password_change",
        category=AuditCategory.AUTH,
        changes={"password": "hunter2", "status_code": 200},
    )
    assert AuditLog.objects.get().changes == {"password": REDACTED, "status_code": 200}


@pytest.mark.django_db
def test_write_failure_is_logged_not_raised(user, caplog):
    with mock.patch.object(
        AuditLog.objects, "create", side_effect=RuntimeError("db down")
    ):
        with caplog.at_level(logging.ERROR, logger="app_audit.utils"):
            recordAudit(
                makeRequest(user),
                "user.login",
                category=AuditCategory.AUTH,
                changes={"otp": "123456"},
            )
    assert "Failed to write audit log for user.login" in caplog.text
    assert "123456" not in caplog.text


# ------------------ client IP ------------------


def test_client_ip_respects_num_proxies():
    request = makeRequest(REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="203.0.113.9")
    with mock.patch("rest_framework.throttling.api_settings") as api_settings:
        api_settings.NUM_PROXIES = 0
        assert getClientIp(request) == "10.0.0.1"
        api_settings.NUM_PROXIES = 1
        assert getClientIp(request) == "203.0.113.9"


def test_invalid_ip_is_none():
    request = makeRequest(REMOTE_ADDR="not-an-ip")
    with mock.patch("rest_framework.throttling.api_settings") as api_settings:
        api_settings.NUM_PROXIES = 0
        assert getClientIp(request) is None


# ------------------ redaction and diff helpers ------------------


def test_redaction_is_recursive_and_key_based():
    value = {
        "password": "a",
        "new_password": "b",
        "refresh_token": "c",
        "Authorization": "Bearer d",
        "client_secret": "e",
        "otp_token": "f",
        "api_key": "g",
        "code": "h",
        "status_code": 200,
        "postcode": "1207",
        "profile": {"email": "x@example.com", "access_token": "i"},
        "items": [{"otp": "1"}, {"title": "kept"}],
    }
    assert redactSecrets(value) == {
        "password": REDACTED,
        "new_password": REDACTED,
        "refresh_token": REDACTED,
        "Authorization": REDACTED,
        "client_secret": REDACTED,
        "otp_token": REDACTED,
        "api_key": REDACTED,
        "code": REDACTED,
        "status_code": 200,
        "postcode": "1207",
        "profile": {"email": "x@example.com", "access_token": REDACTED},
        "items": [{"otp": REDACTED}, {"title": "kept"}],
    }


def test_get_changes_returns_only_changed_fields():
    before = {"title": "A", "status": "draft", "views": 1}
    after = {"title": "B", "status": "draft", "views": 1, "slug": "b"}
    assert getChanges(before, after) == {"slug": [None, "b"], "title": ["A", "B"]}


@pytest.mark.django_db
def test_get_snapshot_is_json_safe(user):
    snapshot = getSnapshot(user, ["email", "date_joined", "is_active"])
    assert snapshot["email"] == "actor@example.com"
    assert isinstance(snapshot["date_joined"], str)
    assert snapshot["is_active"] is True


# ------------------ append-only ------------------


@pytest.mark.django_db
def test_rows_cannot_be_edited_or_deleted_one_by_one(user):
    recordAudit(makeRequest(user), "user.login", category=AuditCategory.AUTH)
    row = AuditLog.objects.get()

    row.action = "tampered"
    with pytest.raises(PermissionError):
        row.save()
    with pytest.raises(PermissionError):
        row.delete()
    with pytest.raises(PermissionError):
        AuditLog.objects.filter(pk=row.pk).update(action="tampered")
    assert AuditLog.objects.get().action == "user.login"


@pytest.mark.django_db
def test_queryset_delete_is_allowed_for_the_purge(user):
    recordAudit(makeRequest(user), "user.login", category=AuditCategory.AUTH)
    AuditLog.objects.all().delete()
    assert not AuditLog.objects.exists()


@pytest.mark.django_db
def test_row_survives_actor_deletion(user):
    recordAudit(makeRequest(user), "user.login", category=AuditCategory.AUTH)
    user.delete()
    row = AuditLog.objects.get()
    assert row.actor is None
    assert row.actor_email == "actor@example.com"


def test_get_changes_summarizes_large_fields():
    before = {"title": "A", "content": "long old text"}
    after = {"title": "A", "content": "long new text"}
    assert getChanges(before, after, summarize=("content",)) == {"content": "(changed)"}


@pytest.mark.django_db
def test_audit_db_error_does_not_break_the_callers_transaction(user):
    def failingCreate(**kwargs):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")  # a real DB error: aborts the transaction

    with transaction.atomic():
        with mock.patch.object(AuditLog.objects, "create", side_effect=failingCreate):
            recordAudit(makeRequest(user), "user.delete", category=AuditCategory.WRITE)
        # without recordAudit's savepoint this query raises "transaction aborted"
        user.first_name = "still works"
        user.save()
    user.refresh_from_db()
    assert user.first_name == "still works"
