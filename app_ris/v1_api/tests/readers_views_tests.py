"""GET ris/v1/admin/readers: the assign menu's radiologists, for anyone who may
assign (2026-12-04). Synthetic data only."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from app_ris.test_utils import makeStaff
from utils_common.test_utils import assertError, assertPaginated

URL = reverse("app_ris:v1:admin-readers")


def makeNamed(role, first_name, last_name="Member", **user_kwargs):
    user, client = makeStaff(role, **user_kwargs)
    user.first_name, user.last_name = first_name, last_name
    user.save(update_fields=["first_name", "last_name"])
    return user, client


@pytest.mark.django_db
class TestReaders:
    @pytest.mark.parametrize("role", ["Front desk", "Technologist", "Radiologist"])
    def test_lists_only_active_radiologists_with_id_and_name(self, role):
        rad, _ = makeNamed("Radiologist", "Rana", "Reader")
        makeNamed("Radiologist", "Gone", is_active=False)
        makeNamed("Technologist", "Tina")
        makeNamed("Admin", "Ada")
        caller, client = makeStaff(role)

        rows = assertPaginated(client.get(URL))

        assert {"id": rad.pk, "name": "Rana Reader"} in rows
        assert all(set(row) == {"id", "name"} for row in rows)  # no email, no roles
        ids = {row["id"] for row in rows}
        assert ids == ({rad.pk, caller.pk} if role == "Radiologist" else {rad.pk})

    def test_direct_sign_permission_counts_and_order_is_by_name(self):
        _, client = makeStaff("Front desk")
        direct, _ = makeNamed(None, "Bea", "Direct")
        direct.user_permissions.add(
            Permission.objects.get(
                codename="sign_report", content_type__app_label="app_report"
            )
        )
        makeNamed("Radiologist", "Abe", "Zed")

        rows = assertPaginated(client.get(URL))

        assert [row["name"] for row in rows] == ["Abe Zed", "Bea Direct"]

    def test_admin_may_list_and_no_role_is_403(self):
        assertPaginated(makeStaff("Admin")[1].get(URL))  # Admin holds assign_order

        assertError(makeStaff(None)[1].get(URL), 403, "permission_denied")

    def test_anonymous_is_401_and_writes_are_405(self, api_client):
        assert api_client.get(URL).status_code == 401
        _, client = makeStaff("Front desk")
        for method in ("post", "put", "patch", "delete"):
            assert getattr(client, method)(URL).status_code == 405, method
