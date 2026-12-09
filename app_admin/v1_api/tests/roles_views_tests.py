import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from rest_framework import status

from app_admin.utils import getPermissionObjects
from app_auth.enums import UserTypeEnum
from utils_common.permission_catalogue import getCataloguedPerms, getPermissionCatalogue
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

ROLES_URL = reverse("app_admin:v1:role-list")
PERMISSIONS_URL = reverse("app_admin:v1:permission-list")

ROLE_PERMS = [
    "auth.view_group",
    "auth.add_group",
    "auth.change_group",
    "auth.delete_group",
    "app_auth.assign_role",
]
BLOG_PERMS = ["app_ris.view_patient", "app_ris.change_patient"]


def roleUrl(pk):
    return reverse("app_admin:v1:role-detail", kwargs={"pk": pk})


def userRolesUrl(pk):
    return reverse("app_admin:v1:user-roles", kwargs={"pk": pk})


def makeRole(name, perm_names):
    role = Group.objects.create(name=name)
    role.permissions.set(getPermissionObjects(perm_names))
    return role


@pytest.fixture
def make_admin(create_user_and_client_for_test_case):
    """An admin with a role of `perm_names` (or a superuser with no roles)."""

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
    """Not a superuser: can manage roles, and holds two patient permissions."""
    return make_admin("manager@example.com", ROLE_PERMS + BLOG_PERMS)


# ------------------ catalogue ------------------


@pytest.mark.django_db
def test_permission_catalogue_lists_installed_modules(superadmin):
    _, client = superadmin
    data = assertSuccess(client.get(PERMISSIONS_URL))
    assert data == getPermissionCatalogue()
    assert "roles" in {module["module"] for module in data}


# ------------------ role CRUD (superadmin) ------------------


@pytest.mark.django_db
def test_role_crud(superadmin, make_admin):
    _, client = superadmin

    created = assertSuccess(
        client.post(
            ROLES_URL, {"name": " Editors ", "permissions": BLOG_PERMS}, format="json"
        ),
        status.HTTP_201_CREATED,
    )
    assert created["name"] == "Editors"
    assert created["permissions"] == sorted(BLOG_PERMS)
    assert created["user_count"] == 0

    member, _ = make_admin("member@example.com")
    member.groups.add(created["id"])

    listed = assertPaginated(client.get(ROLES_URL))
    assert {
        "id": created["id"],
        "name": "Editors",
        "permissions": sorted(BLOG_PERMS),
        "user_count": 1,
    } in listed

    updated = assertSuccess(
        client.put(
            roleUrl(created["id"]),
            {"name": "Blog readers", "permissions": ["app_ris.view_patient"]},
            format="json",
        )
    )
    assert updated["name"] == "Blog readers"
    assert updated["permissions"] == ["app_ris.view_patient"]

    assert assertSuccess(client.get(roleUrl(created["id"])))["user_count"] == 1

    assert (
        client.delete(roleUrl(created["id"])).status_code == status.HTTP_204_NO_CONTENT
    )
    assert not Group.objects.filter(pk=created["id"]).exists()
    assertError(client.get(roleUrl(created["id"])), 404, "not_found")


@pytest.mark.django_db
def test_superadmin_can_grant_every_catalogued_permission(superadmin):
    _, client = superadmin
    perms = sorted(getCataloguedPerms())
    data = assertSuccess(
        client.post(ROLES_URL, {"name": "All", "permissions": perms}, format="json"),
        201,
    )
    assert data["permissions"] == perms


@pytest.mark.django_db
def test_unknown_role_is_404(superadmin):
    _, client = superadmin
    assertError(
        client.put(roleUrl(999999), {"name": "x", "permissions": []}, format="json"),
        404,
        "not_found",
    )
    assertError(client.delete(roleUrl(999999)), 404, "not_found")


# ------------------ guards ------------------


@pytest.mark.django_db
def test_g1_cannot_grant_permission_not_held(role_manager):
    _, client = role_manager
    ok = client.post(
        ROLES_URL, {"name": "Blog", "permissions": BLOG_PERMS}, format="json"
    )
    assertSuccess(ok, 201)

    resp = client.post(
        ROLES_URL,
        {"name": "Sneaky", "permissions": ["app_auth.delete_user"]},
        format="json",
    )
    assert "app_auth.delete_user" in assertError(resp, 403, "permission_not_held")
    assert not Group.objects.filter(name="Sneaky").exists()


@pytest.mark.django_db
def test_g1_applies_on_update(role_manager):
    _, client = role_manager
    role = makeRole("Blog", ["app_ris.view_patient"])
    resp = client.put(
        roleUrl(role.pk),
        {
            "name": "Blog",
            "permissions": ["app_ris.view_patient", "app_auth.delete_user"],
        },
        format="json",
    )
    assertError(resp, 403, "permission_not_held")


@pytest.mark.django_db
def test_g2_cannot_edit_or_delete_stronger_role(role_manager):
    _, client = role_manager
    strong = makeRole("Full", sorted(getCataloguedPerms()))
    body = {"name": "Full", "permissions": ["app_ris.view_patient"]}
    assertError(
        client.put(roleUrl(strong.pk), body, format="json"), 403, "role_not_manageable"
    )
    assertError(client.delete(roleUrl(strong.pk)), 403, "role_not_manageable")
    assert Group.objects.filter(pk=strong.pk).exists()


@pytest.mark.django_db
def test_g3_cannot_change_own_roles(role_manager):
    user, client = role_manager
    resp = client.put(userRolesUrl(user.pk), {"role_ids": []}, format="json")
    assertError(resp, 403, "cannot_change_own_roles")
    assert user.groups.count() == 1


@pytest.mark.django_db
def test_g4_roles_only_for_admins(role_manager, make_admin):
    _, client = role_manager
    normal, _ = make_admin("normal@example.com", user_type=UserTypeEnum.NORM_USER.value)
    role = makeRole("Blog", ["app_ris.view_patient"])
    resp = client.put(userRolesUrl(normal.pk), {"role_ids": [role.pk]}, format="json")
    assertError(resp, 422, "not_an_admin")


@pytest.mark.django_db
def test_g5_cannot_change_superuser_roles(role_manager, make_admin):
    _, client = role_manager
    other_super, _ = make_admin("other-super@example.com", superuser=True)
    resp = client.put(userRolesUrl(other_super.pk), {"role_ids": []}, format="json")
    assertError(resp, 403, "role_not_manageable")


@pytest.mark.django_db
def test_g2_assignment_only_with_manageable_roles(role_manager, make_admin):
    _, client = role_manager
    target, _ = make_admin("target@example.com")
    blog = makeRole("Blog", ["app_ris.view_patient"])
    strong = makeRole("Full", sorted(getCataloguedPerms()))

    # adding a stronger role
    resp = client.put(userRolesUrl(target.pk), {"role_ids": [strong.pk]}, format="json")
    assertError(resp, 403, "role_not_manageable")

    # removing a stronger role the target already has
    target.groups.add(strong)
    resp = client.put(userRolesUrl(target.pk), {"role_ids": [blog.pk]}, format="json")
    assertError(resp, 403, "role_not_manageable")
    assert set(target.groups.all()) == {strong}


@pytest.mark.django_db
def test_g6_unknown_permission_is_422(superadmin):
    _, client = superadmin
    resp = client.post(
        ROLES_URL,
        {"name": "Bad", "permissions": ["auth.view_permission", "nope.nothing"]},
        format="json",
    )
    assertValidationError(resp, "permissions")


@pytest.mark.django_db
def test_g7_duplicate_name_is_409(superadmin):
    _, client = superadmin
    makeRole("Editors", [])
    other = makeRole("Readers", [])
    assertError(
        client.post(ROLES_URL, {"name": "editors", "permissions": []}, format="json"),
        409,
        "role_name_taken",
    )
    assertError(
        client.put(
            roleUrl(other.pk), {"name": "EDITORS", "permissions": []}, format="json"
        ),
        409,
        "role_name_taken",
    )
    # keeping its own name is fine
    assertSuccess(
        client.put(
            roleUrl(other.pk), {"name": "Readers", "permissions": []}, format="json"
        )
    )


@pytest.mark.django_db
def test_g8_unknown_role_ids_is_422(superadmin, make_admin):
    _, client = superadmin
    target, _ = make_admin("target@example.com")
    resp = client.put(userRolesUrl(target.pk), {"role_ids": [999999]}, format="json")
    assertValidationError(resp, "role_ids")


@pytest.mark.django_db
def test_assign_unknown_user_is_404(superadmin):
    _, client = superadmin
    assertError(
        client.put(userRolesUrl(999999), {"role_ids": []}, format="json"),
        404,
        "not_found",
    )


# ------------------ end to end ------------------


@pytest.mark.django_db
def test_assigned_role_grants_and_removal_revokes_access(role_manager, make_admin):
    _, manager_client = role_manager
    target, target_client = make_admin("target@example.com")
    posts_url = reverse("app_ris:v1:admin-patient-list")
    assertError(target_client.get(posts_url), 403, "permission_denied")

    role = makeRole("Blog", ["app_ris.view_patient"])
    data = assertSuccess(
        manager_client.put(
            userRolesUrl(target.pk), {"role_ids": [role.pk]}, format="json"
        )
    )
    assert data == {"user_id": target.pk, "roles": [{"id": role.pk, "name": "Blog"}]}
    assertPaginated(target_client.get(posts_url))

    assertSuccess(
        manager_client.put(userRolesUrl(target.pk), {"role_ids": []}, format="json")
    )
    assertError(target_client.get(posts_url), 403, "permission_denied")


@pytest.mark.django_db
def test_deleting_role_revokes_members_access(superadmin, make_admin):
    _, client = superadmin
    target, target_client = make_admin("target@example.com")
    role = makeRole("Blog", ["app_ris.view_patient"])
    target.groups.add(role)
    posts_url = reverse("app_ris:v1:admin-patient-list")
    assertPaginated(target_client.get(posts_url))

    client.delete(roleUrl(role.pk))
    assertError(target_client.get(posts_url), 403, "permission_denied")


# ------------------ admin users list ------------------


@pytest.mark.django_db
def test_users_list_includes_user_type_and_roles(
    superadmin, make_admin, django_assert_max_num_queries
):
    _, client = superadmin
    for i in range(5):
        user, _ = make_admin(f"admin{i}@example.com")
        user.groups.add(makeRole(f"Role {i}", []))

    url = reverse("app_admin:v1:user-list")
    with django_assert_max_num_queries(6):  # no query per user
        results = assertPaginated(client.get(url, {"page_size": 50}))

    by_email = {row["email"]: row for row in results}
    assert by_email["admin3@example.com"]["user_type"] == "admin"
    assert by_email["admin3@example.com"]["roles"] == [
        {"id": Group.objects.get(name="Role 3").pk, "name": "Role 3"}
    ]
    assert by_email["super@example.com"]["roles"] == []
