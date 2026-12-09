"""Admin writes (users, roles, role assignment) write the right audit rows."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from app_admin.utils import getPermissionObjects
from app_audit import actions
from app_audit.models import AuditLog, AuditStatus
from app_audit.test_utils import assertAudited, assertNotAudited
from app_auth.enums import UserTypeEnum
from utils_common.permission_catalogue import getCataloguedPerms

FAILED = AuditStatus.FAILED
BLOG_PERMS = ["app_ris.change_patient", "app_ris.view_patient"]
ROLE_PERMS = [
    "auth.view_group",
    "auth.add_group",
    "auth.change_group",
    "auth.delete_group",
    "app_auth.assign_role",
]


def makeRole(name, perm_names):
    role = Group.objects.create(name=name)
    role.permissions.set(getPermissionObjects(perm_names))
    return role


@pytest.fixture
def make_admin(create_user_and_client_for_test_case):
    def make(email, perm_names=(), superuser=False, user_type=UserTypeEnum.ADMIN.value):
        user, client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "email": email,
                "username": email,
                "user_type": user_type,
                "is_superuser": superuser,
            }
        )
        if perm_names:
            user.groups.add(makeRole(f"own role of {email}", perm_names))
        return user, client

    return make


@pytest.fixture
def superadmin(make_admin):
    return make_admin("super@example.com", superuser=True)


@pytest.fixture
def role_manager(make_admin):
    return make_admin("manager@example.com", ROLE_PERMS + BLOG_PERMS)


# ------------------ users ------------------


@pytest.mark.django_db
def test_user_delete_keeps_who_was_deleted(superadmin, make_admin):
    admin, client = superadmin
    target, _ = make_admin("gone@example.com")
    target_id = target.pk
    client.delete(reverse("app_admin:v1:user-detail", kwargs={"pk": target_id}))

    row = assertAudited(actions.USER_DELETE, actor=admin)
    assert (row.target_type, row.target_id, row.target_repr) == (
        "app_auth.user",
        str(target_id),
        "gone@example.com",
    )
    assert row.changes == {
        "email": ["gone@example.com", None],
        "is_superuser": [False, None],
        "user_type": ["admin", None],
    }


@pytest.mark.django_db
def test_user_delete_self_is_recorded_as_failed(superadmin):
    admin, client = superadmin
    client.delete(reverse("app_admin:v1:user-detail", kwargs={"pk": admin.pk}))
    assertAudited(
        actions.USER_DELETE,
        FAILED,
        actor=admin,
        target=admin,
        changes={"reason": "cannot_delete_self"},
    )


# ------------------ roles ------------------


@pytest.mark.django_db
def test_role_create_update_delete(superadmin, make_admin):
    admin, client = superadmin
    resp = client.post(
        reverse("app_admin:v1:role-list"),
        {"name": "Editors", "permissions": BLOG_PERMS},
        format="json",
    )
    role = Group.objects.get(pk=resp.json()["data"]["id"])
    assertAudited(
        actions.ROLE_CREATE,
        actor=admin,
        target=role,
        changes={
            "name": [None, "Editors"],
            "permissions": {"added": BLOG_PERMS, "removed": []},
        },
    )

    detail = reverse("app_admin:v1:role-detail", kwargs={"pk": role.pk})
    client.put(
        detail,
        {
            "name": "Writers",
            "permissions": ["app_ris.view_patient", "app_ris.add_patient"],
        },
        format="json",
    )
    assertAudited(
        actions.ROLE_UPDATE,
        target=role,
        changes={
            "name": ["Editors", "Writers"],
            "permissions": {
                "added": ["app_ris.add_patient"],
                "removed": ["app_ris.change_patient"],
            },
        },
    )

    member, _ = make_admin("member@example.com")
    member.groups.add(role)
    role_id = role.pk
    client.delete(detail)
    row = assertAudited(actions.ROLE_DELETE, actor=admin)
    assert row.target_id == str(role_id) and row.target_repr == "Writers"
    assert row.changes == {
        "name": ["Writers", None],
        "permissions": {
            "added": [],
            "removed": ["app_ris.add_patient", "app_ris.view_patient"],
        },
        "user_count": 1,
    }


@pytest.mark.django_db
def test_unchanged_role_update_is_not_audited(superadmin):
    _, client = superadmin
    role = makeRole("Same", BLOG_PERMS)
    client.put(
        reverse("app_admin:v1:role-detail", kwargs={"pk": role.pk}),
        {"name": "Same", "permissions": BLOG_PERMS},
        format="json",
    )
    assertNotAudited(actions.ROLE_UPDATE)


@pytest.mark.django_db
def test_grant_guard_denials_are_recorded(role_manager, make_admin):
    manager, client = role_manager
    strong = makeRole("Full", sorted(getCataloguedPerms()))
    target, _ = make_admin("target@example.com")
    normal, _ = make_admin("normal@example.com", user_type=UserTypeEnum.NORM_USER.value)

    client.post(
        reverse("app_admin:v1:role-list"),
        {"name": "Sneaky", "permissions": ["app_auth.delete_user"]},
        format="json",
    )
    client.put(
        reverse("app_admin:v1:role-detail", kwargs={"pk": strong.pk}),
        {"name": "Full", "permissions": []},
        format="json",
    )
    client.delete(reverse("app_admin:v1:role-detail", kwargs={"pk": strong.pk}))
    roles_url = lambda user: reverse("app_admin:v1:user-roles", kwargs={"pk": user.pk})  # noqa: E731
    client.put(roles_url(manager), {"role_ids": []}, format="json")
    client.put(roles_url(normal), {"role_ids": []}, format="json")
    client.put(roles_url(target), {"role_ids": [strong.pk]}, format="json")

    failed = {
        (row.action, row.changes["reason"], row.target_id)
        for row in AuditLog.objects.filter(status=FAILED)
    }
    assert failed == {
        (actions.ROLE_CREATE, "permission_not_held", ""),
        (actions.ROLE_UPDATE, "role_not_manageable", str(strong.pk)),
        (actions.ROLE_DELETE, "role_not_manageable", str(strong.pk)),
        (actions.USER_ROLES_CHANGE, "cannot_change_own_roles", str(manager.pk)),
        (actions.USER_ROLES_CHANGE, "not_an_admin", str(normal.pk)),
        (actions.USER_ROLES_CHANGE, "role_not_manageable", str(target.pk)),
    }
    sneaky = AuditLog.objects.get(action=actions.ROLE_CREATE)
    assert sneaky.changes["permissions"] == ["app_auth.delete_user"]
    assert AuditLog.objects.filter(status=AuditStatus.SUCCESS).count() == 0


@pytest.mark.django_db
def test_role_assignment_records_added_and_removed(superadmin, make_admin):
    admin, client = superadmin
    target, _ = make_admin("target@example.com")
    editors, support = makeRole("Editors", []), makeRole("Support", [])
    target.groups.add(support)

    url = reverse("app_admin:v1:user-roles", kwargs={"pk": target.pk})
    client.put(url, {"role_ids": [editors.pk]}, format="json")
    assertAudited(
        actions.USER_ROLES_CHANGE,
        actor=admin,
        target=target,
        changes={"roles": {"added": ["Editors"], "removed": ["Support"]}},
    )

    client.put(url, {"role_ids": [editors.pk]}, format="json")  # no change
    assert AuditLog.objects.filter(action=actions.USER_ROLES_CHANGE).count() == 1
