"""Imaging permission sets of the seeded roles (MLD §6) and the permission catalogue."""

import pytest
from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse

from app_admin.management.commands.seed_clinical_roles import CLINICAL_ROLES
from app_ris.test_utils import makeStaff
from utils_common.test_utils import assertSuccess

# 2026-12-04: a case comes in by Import only (no study upload, so no
# add_instance); Front desk and Technologist import and fix it
DESK_IMAGING = {
    "app_imaging.view_instance",
    "app_imaging.delete_instance",
    "app_imaging.change_study",
    # phase 7 (Sectra model): import by accession, view and attach Mismatch rows
    "app_imaging.import_images",
    "app_imaging.view_unmatchedstudy",
    "app_imaging.attach_unmatchedstudy",
}
TECH_IMAGING = DESK_IMAGING | {
    "app_imaging.view_annotation",  # phase 4: technologists see annotations only
}
# phase 7: Admin works the Mismatch worklist and alone discards from it; it never imports (2026-12-06)
ADMIN_IMAGING = {
    "app_imaging.view_unmatchedstudy",
    "app_imaging.attach_unmatchedstudy",
    "app_imaging.delete_unmatchedstudy",
}
# the radiologist views and reads; never uploads, imports or edits tags
RADIOLOGIST_IMAGING = {
    "app_imaging.view_instance",
    "app_imaging.view_annotation",
    "app_imaging.set_comparison_study",
    "app_imaging.add_annotation",
    "app_imaging.change_annotation",
    "app_imaging.delete_annotation",
}


def imagingPerms(role):
    return {p for p in CLINICAL_ROLES[role] if p.startswith("app_imaging.")}


def dbImagingPerms(role):
    group = Group.objects.get(name=role)
    return {
        f"{p.content_type.app_label}.{p.codename}"
        for p in group.permissions.select_related("content_type")
        if p.content_type.app_label == "app_imaging"
    }


@pytest.mark.django_db
class TestImagingRolePermissions:
    # BT2.137
    def test_seeded_roles_hold_exactly_their_imaging_permissions(self):
        call_command("seed_clinical_roles", verbosity=0)

        assert dbImagingPerms("Technologist") == TECH_IMAGING
        assert dbImagingPerms("Radiologist") == RADIOLOGIST_IMAGING
        assert dbImagingPerms("Front desk") == DESK_IMAGING
        assert dbImagingPerms("Admin") == ADMIN_IMAGING

    # BT2.138
    def test_only_the_radiologist_can_set_the_comparison_study(self):
        assert "app_imaging.set_comparison_study" not in imagingPerms("Technologist")
        assert "app_imaging.set_comparison_study" in imagingPerms("Radiologist")

    # BT2.139
    def test_nobody_gets_study_create_delete_or_instance_edit(self):
        everything = {p for role in CLINICAL_ROLES for p in CLINICAL_ROLES[role]}

        for forbidden in (
            "app_imaging.add_study",
            "app_imaging.delete_study",
            "app_imaging.add_instance",  # study upload removed (2026-12-04)
            "app_imaging.view_study",
            "app_imaging.change_instance",
            "app_imaging.add_series",
            "app_imaging.delete_series",
        ):
            assert forbidden not in everything

    # BT2.140
    def test_every_catalogued_imaging_permission_exists(self, db):
        config = apps.get_app_config("app_imaging")
        for module in config.permission_modules:
            for dotted in module["actions"].values():
                app_label, codename = dotted.split(".")
                assert Permission.objects.filter(
                    content_type__app_label=app_label, codename=codename
                ).exists(), dotted

    # BT2.141
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Technologist", TECH_IMAGING),
            ("Radiologist", RADIOLOGIST_IMAGING),
            ("Front desk", DESK_IMAGING),
        ],
    )
    def test_user_permissions_endpoint_reports_them(self, role, expected):
        _, client = makeStaff(role)

        permissions = set(
            assertSuccess(client.get(reverse("app_auth:v1:user-permissions")))[
                "permissions"
            ]
        )

        assert {p for p in permissions if p.startswith("app_imaging.")} == expected
