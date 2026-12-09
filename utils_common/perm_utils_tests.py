import pytest
from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from django.urls import path, reverse
from rest_framework import status

from app_auth.enums import UserTypeEnum
from utils_common.base_views import AdminBaseAPIView
from utils_common.response_utils import getSuccessResponse
from utils_common.test_utils import assertError, assertSuccess

USERS_URL = "app_admin:v1:user-list"


class PartlyMappedView(AdminBaseAPIView):
    required_perms = {"GET": ["app_auth.view_user"]}  # POST deliberately unmapped

    def get(self, request):
        return getSuccessResponse("ok")

    def post(self, request):
        return getSuccessResponse("ok")


urlpatterns = [path("perm-test/", PartlyMappedView.as_view())]


def grant(user, *perm_names):
    role = Group.objects.create(name=f"role {user.pk}")
    for perm_name in perm_names:
        app_label, codename = perm_name.split(".")
        role.permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    user.groups.add(role)
    return role


@pytest.fixture
def make_client(create_user_and_client_for_test_case):
    def make(user_type=UserTypeEnum.ADMIN.value, **extra):
        user, client, _ = create_user_and_client_for_test_case(
            user_kwargs={"user_type": user_type, **extra}
        )
        return user, client

    return make


@pytest.mark.django_db
def test_superuser_without_roles_passes(make_client):
    _, client = make_client(is_superuser=True)
    assert client.get(reverse(USERS_URL)).status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_admin_without_roles_is_denied(make_client):
    _, client = make_client()
    assertError(client.get(reverse(USERS_URL)), 403, "permission_denied")


@pytest.mark.django_db
def test_admin_with_permission_passes_only_that_action(make_client):
    user, client = make_client()
    grant(user, "app_auth.view_user")
    assert client.get(reverse(USERS_URL)).status_code == status.HTTP_200_OK

    detail = reverse("app_admin:v1:user-detail", kwargs={"pk": user.pk})
    assertError(client.delete(detail), 403, "permission_denied")


@pytest.mark.django_db
def test_normal_user_with_role_is_still_denied(make_client):
    user, client = make_client(user_type=UserTypeEnum.NORM_USER.value)
    grant(user, "app_auth.view_user")
    assertError(client.get(reverse(USERS_URL)), 403, "permission_denied")


@pytest.mark.django_db
def test_removing_role_applies_on_next_request(make_client):
    user, client = make_client()
    role = grant(user, "app_auth.view_user")
    assert client.get(reverse(USERS_URL)).status_code == status.HTTP_200_OK

    user.groups.remove(role)
    # same access token: permissions are read from the DB, not the JWT
    assertError(client.get(reverse(USERS_URL)), 403, "permission_denied")


@pytest.mark.django_db
def test_head_uses_get_permission(make_client):
    user, client = make_client()
    # HEAD responses have no body: compare status only
    assert client.head(reverse(USERS_URL)).status_code == status.HTTP_403_FORBIDDEN
    grant(user, "app_auth.view_user")
    assert client.head(reverse(USERS_URL)).status_code == status.HTTP_200_OK


@pytest.mark.django_db
@override_settings(ROOT_URLCONF=__name__)
def test_unmapped_method_fails_closed_even_for_superuser(make_client):
    _, client = make_client(is_superuser=True)
    assertSuccess(client.get("/perm-test/"), 200)
    assertError(client.post("/perm-test/"), 403, "permission_denied")


@pytest.mark.django_db
@override_settings(ROOT_URLCONF=__name__)
def test_unimplemented_method_is_still_405(make_client):
    _, client = make_client(is_superuser=True)
    assertError(client.patch("/perm-test/"), 405, "method_not_allowed")
