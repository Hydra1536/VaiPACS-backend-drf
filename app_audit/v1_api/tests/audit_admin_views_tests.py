from datetime import timedelta
import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from app_admin.utils import getPermissionObjects
from app_audit import actions
from app_audit.models import AuditCategory, AuditLog, AuditStatus
from app_audit.test_utils import assertAudited, assertNoSecretInAudit
from app_audit.utils import getPurgeCutoff, purgeAuditLogs
from app_auth.enums import UserTypeEnum
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

LOGS_URL = reverse("app_audit:v1:admin-log-list")
ACTIONS_URL = reverse("app_audit:v1:admin-action-list")
PREVIEW_URL = reverse("app_audit:v1:admin-log-purge-preview")
PURGE_URL = reverse("app_audit:v1:admin-log-purge")
PASSWORD = "Str0ng-pass-123"


def makeRow(days_ago=0, **fields):
    defaults = {"category": AuditCategory.AUTH, "action": actions.USER_LOGIN}
    return AuditLog.objects.create(
        created_at=timezone.now() - timedelta(days=days_ago), **{**defaults, **fields}
    )


@pytest.fixture
def make_admin(create_user_and_client_for_test_case):
    def make(email, perm_names=(), superuser=False, user_type=UserTypeEnum.ADMIN.value):
        user, client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "email": email,
                "username": email,
                "user_type": user_type,
                "is_superuser": superuser,
            },
            password=PASSWORD,
        )
        if perm_names:
            role = Group.objects.create(name=f"role of {email}")
            role.permissions.set(getPermissionObjects(perm_names))
            user.groups.add(role)
        return user, client

    return make


@pytest.fixture
def superadmin(make_admin):
    return make_admin("super@example.com", superuser=True)


# ------------------ list ------------------


@pytest.mark.django_db
def test_list_shape_and_newest_first(superadmin):
    _, client = superadmin
    old = makeRow(days_ago=2, actor_email="a@example.com")
    new = makeRow(days_ago=1)
    rows = assertPaginated(client.get(LOGS_URL))
    assert [row["id"] for row in rows] == [new.pk, old.pk]
    assert set(rows[0]) == {
        "id",
        "created_at",
        "category",
        "action",
        "status",
        "actor",
        "actor_email",
        "target_type",
        "target_id",
        "target_repr",
        "changes",
        "ip",
        "user_agent",
    }


@pytest.mark.django_db
def test_list_filters(superadmin, make_admin):
    _, client = superadmin
    actor, _ = make_admin("actor@example.com")
    makeRow(
        actor=actor,
        actor_email="actor@example.com",
        action=actions.ROLE_CREATE,
        category=AuditCategory.WRITE,
    )
    makeRow(
        action=actions.ROLE_DELETE,
        category=AuditCategory.WRITE,
        status=AuditStatus.FAILED,
    )
    makeRow(action=actions.USER_LOGIN, target_type="app_auth.user", target_id="7")
    makeRow(days_ago=10, action=actions.USER_LOGOUT)

    def actionsFor(**params):
        return sorted(
            row["action"] for row in assertPaginated(client.get(LOGS_URL, params))
        )

    assert actionsFor(actor=actor.pk) == [actions.ROLE_CREATE]
    assert actionsFor(actor_email="ACTOR@") == [actions.ROLE_CREATE]
    assert actionsFor(action="role.") == [actions.ROLE_CREATE, actions.ROLE_DELETE]
    assert actionsFor(action=actions.USER_LOGIN) == [actions.USER_LOGIN]
    assert actionsFor(action="role") == []  # no dot: exact match only
    assert actionsFor(category="write") == [actions.ROLE_CREATE, actions.ROLE_DELETE]
    assert actionsFor(status="failed") == [actions.ROLE_DELETE]
    assert actionsFor(target_type="app_auth.user", target_id="7") == [
        actions.USER_LOGIN
    ]
    before = (timezone.now() - timedelta(days=5)).isoformat()
    assert actionsFor(created_before=before) == [actions.USER_LOGOUT]
    day = (timezone.now() - timedelta(days=5)).date().isoformat()  # date only
    assert actionsFor(created_before=day) == [actions.USER_LOGOUT]
    assert len(actionsFor(created_after=before)) == 3


@pytest.mark.django_db
def test_list_invalid_filters_are_422(superadmin):
    _, client = superadmin
    resp = client.get(
        LOGS_URL, {"category": "nope", "created_after": "yesterday", "actor": "x"}
    )
    assertValidationError(resp, "category", "created_after", "actor")


@pytest.mark.django_db
def test_list_is_paginated(superadmin):
    _, client = superadmin
    for _ in range(3):
        makeRow()
    body = client.get(LOGS_URL, {"page_size": 2}).json()
    assert body["count"] == 3 and len(body["results"]) == 2 and body["next"]


@pytest.mark.django_db
def test_actions_endpoint(superadmin):
    _, client = superadmin
    data = assertSuccess(client.get(ACTIONS_URL))
    assert data == sorted(data)
    assert {actions.USER_LOGIN, actions.ROLE_CREATE, actions.AUDITLOG_PURGE} <= set(
        data
    )


# ------------------ access ------------------


@pytest.mark.django_db
def test_access(make_admin, api_client):
    _, viewer = make_admin("viewer@example.com", ["app_audit.view_auditlog"])
    _, no_role = make_admin("norole@example.com")
    _, normal = make_admin(
        "normal@example.com",
        ["app_audit.view_auditlog"],
        user_type=UserTypeEnum.NORM_USER.value,
    )
    for url in (LOGS_URL, ACTIONS_URL, PREVIEW_URL):
        assert viewer.get(url).status_code == 200
        assertError(no_role.get(url), 403, "permission_denied")
        assertError(normal.get(url), 403, "permission_denied")
        assertError(api_client.get(url), 401, "not_authenticated")


# ------------------ purge ------------------


@pytest.mark.django_db
def test_purge_preview(superadmin):
    _, client = superadmin
    makeRow(days_ago=400)
    makeRow(days_ago=500)
    makeRow(days_ago=100)
    data = assertSuccess(client.get(PREVIEW_URL))
    assert data["older_than_days"] == 365 and data["count"] == 2
    assert (
        assertSuccess(client.get(PREVIEW_URL, {"older_than_days": 450}))["count"] == 1
    )
    assertValidationError(
        client.get(PREVIEW_URL, {"older_than_days": 364}), "older_than_days"
    )


@pytest.mark.django_db
def test_purge_deletes_only_old_rows_and_is_audited(superadmin):
    admin, client = superadmin
    old = [makeRow(days_ago=400), makeRow(days_ago=800)]
    recent = makeRow(days_ago=300)

    data = assertSuccess(client.post(PURGE_URL, {"password": PASSWORD}, format="json"))
    assert data["deleted"] == 2 and data["older_than_days"] == 365

    assert not AuditLog.objects.filter(pk__in=[row.pk for row in old]).exists()
    assert AuditLog.objects.filter(pk=recent.pk).exists()
    row = assertAudited(actions.AUDITLOG_PURGE, actor=admin)
    assert row.changes["deleted"] == 2 and row.changes["older_than_days"] == 365
    assertNoSecretInAudit(PASSWORD)


@pytest.mark.django_db
def test_purge_in_batches():
    for _ in range(5):
        makeRow(days_ago=400)
    recent = makeRow(days_ago=10)
    # 5 old rows with batch size 2: three batches
    assert purgeAuditLogs(getPurgeCutoff(365), batch_size=2) == 5
    assert list(AuditLog.objects.values_list("id", flat=True)) == [recent.pk]


@pytest.mark.django_db
def test_purge_refuses_less_than_365_days(superadmin):
    _, client = superadmin
    makeRow(days_ago=200)
    resp = client.post(
        PURGE_URL, {"password": PASSWORD, "older_than_days": 100}, format="json"
    )
    assertValidationError(resp, "older_than_days")
    assert AuditLog.objects.count() == 1


@pytest.mark.django_db
def test_purge_wrong_password(superadmin):
    admin, client = superadmin
    makeRow(days_ago=400)
    resp = client.post(PURGE_URL, {"password": "wrong-one"}, format="json")
    assertValidationError(resp, "password")
    assert (
        AuditLog.objects.filter(
            created_at__lt=timezone.now() - timedelta(days=365)
        ).count()
        == 1
    )
    assertAudited(
        actions.AUDITLOG_PURGE,
        AuditStatus.FAILED,
        actor=admin,
        changes={"reason": "wrong_password", "older_than_days": 365},
    )
    assertNoSecretInAudit("wrong-one")


@pytest.mark.django_db
def test_purge_needs_delete_permission(make_admin):
    _, viewer = make_admin("viewer@example.com", ["app_audit.view_auditlog"])
    makeRow(days_ago=400)
    assertError(
        viewer.post(PURGE_URL, {"password": PASSWORD}, format="json"),
        403,
        "permission_denied",
    )

    _, deleter = make_admin("deleter@example.com", ["app_audit.delete_auditlog"])
    assertSuccess(deleter.post(PURGE_URL, {"password": PASSWORD}, format="json"))
