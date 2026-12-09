import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from app_admin.utils import getPermissionObjects
from app_auth.enums import UserTypeEnum
from utils_common.permission_catalogue import getCataloguedPerms, getPermissionCatalogue
from utils_common.test_utils import assertError, assertSuccess

URL = reverse("app_auth:v1:user-permissions")


@pytest.fixture
def make_user(create_user_and_client_for_test_case):
    """A user with optional roles; returns (user, client)."""

    def make(user_type=UserTypeEnum.ADMIN.value, superuser=False, **roles):
        user, client, _ = create_user_and_client_for_test_case(
            user_kwargs={"user_type": user_type, "is_superuser": superuser}
        )
        for name, perm_names in roles.items():
            role = Group.objects.create(name=name)
            role.permissions.set(getPermissionObjects(perm_names))
            user.groups.add(role)
        return user, client

    return make


@pytest.mark.django_db
def test_superuser_gets_every_catalogued_permission(make_user):
    _, client = make_user(superuser=True)
    data = assertSuccess(client.get(URL))
    assert data["is_superuser"] is True and data["is_admin"] is True
    assert data["permissions"] == sorted(getCataloguedPerms())
    assert data["modules"] == {
        module["module"]: list(module["actions"]) for module in getPermissionCatalogue()
    }


@pytest.mark.django_db
def test_admin_gets_permissions_of_their_roles(make_user):
    _, client = make_user(
        Editors=["app_ris.view_order", "app_ris.change_order"],
        Support=["app_audit.view_auditlog"],
    )
    data = assertSuccess(client.get(URL))
    assert data["is_superuser"] is False and data["is_admin"] is True
    assert [role["name"] for role in data["roles"]] == ["Editors", "Support"]
    assert data["permissions"] == [
        "app_audit.view_auditlog",
        "app_ris.change_order",
        "app_ris.view_order",
    ]
    assert data["modules"] == {
        "orders": ["view", "edit"],
        "audit_log": ["view"],
    }


@pytest.mark.django_db
def test_admin_without_roles_gets_nothing(make_user):
    _, client = make_user()
    data = assertSuccess(client.get(URL))
    assert data["is_admin"] is True
    assert data["roles"] == [] and data["permissions"] == [] and data["modules"] == {}


@pytest.mark.django_db
def test_normal_user_with_role_gets_nothing(make_user):
    # roles don't open the admin area to normal users, so nothing is reported
    _, client = make_user(
        user_type=UserTypeEnum.NORM_USER.value, Editors=["app_ris.view_order"]
    )
    data = assertSuccess(client.get(URL))
    assert data == {
        "is_superuser": False,
        "is_admin": False,
        "roles": [],
        "permissions": [],
        "modules": {},
    }


@pytest.mark.django_db
def test_non_catalogued_permissions_are_not_returned(make_user):
    _, client = make_user(Mixed=["app_ris.view_order", "auth.view_permission"])
    assert assertSuccess(client.get(URL))["permissions"] == ["app_ris.view_order"]


@pytest.mark.django_db
def test_role_change_shows_on_next_call(make_user):
    user, client = make_user(Editors=["app_ris.view_order"])
    assert assertSuccess(client.get(URL))["permissions"] == ["app_ris.view_order"]
    user.groups.clear()
    assert assertSuccess(client.get(URL))["permissions"] == []


@pytest.mark.django_db
def test_anonymous_is_401(api_client):
    assertError(api_client.get(URL), 401, "not_authenticated")
