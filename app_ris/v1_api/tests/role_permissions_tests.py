import pytest
from django.urls import reverse

from app_admin.management.commands.seed_clinical_roles import CLINICAL_ROLES
from app_ris.test_utils import makeStaff
from utils_common.permission_catalogue import getCataloguedPerms
from utils_common.test_utils import assertSuccess

URL = "app_auth:v1:user-permissions"


@pytest.mark.django_db
@pytest.mark.parametrize("role", list(CLINICAL_ROLES))
def test_permissions_match_role(role):
    _, client = makeStaff(role)

    data = assertSuccess(client.get(reverse(URL)))

    assert data["is_admin"] is True
    assert data["is_superuser"] is False
    assert [item["name"] for item in data["roles"]] == [role]
    # the endpoint reports catalogued permissions only
    assert data["permissions"] == sorted(
        set(CLINICAL_ROLES[role]) & set(getCataloguedPerms())
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role, allowed",
    # 2026-12-04: the radiologist changes the priority (change_order)
    [("Technologist", set()), ("Radiologist", {"app_ris.change_order"})],
)
def test_read_only_roles_get_no_ris_write_permission(role, allowed):
    # they never create or delete patients or orders
    _, client = makeStaff(role)

    permissions = assertSuccess(client.get(reverse(URL)))["permissions"]

    assert {
        perm
        for perm in permissions
        if perm.startswith("app_ris.")
        and perm.split(".")[1].split("_")[0] in {"add", "change", "delete"}
    } == allowed
