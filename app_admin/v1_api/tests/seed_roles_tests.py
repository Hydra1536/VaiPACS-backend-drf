import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command

from app_admin.management.commands.seed_clinical_roles import CLINICAL_ROLES


def getPermNames(group):
    return {
        f"{perm.content_type.app_label}.{perm.codename}"
        for perm in group.permissions.select_related("content_type")
    }


def getSnapshot():
    return {group.name: getPermNames(group) for group in Group.objects.all()}


def getPerm(codename):
    return Permission.objects.get(codename=codename, content_type__app_label="app_ris")


@pytest.mark.django_db
class TestSeedClinicalRoles:
    def test_seed_creates_roles(self):
        call_command("seed_clinical_roles", verbosity=0)

        assert set(getSnapshot()) == set(CLINICAL_ROLES)
        for name, perms in CLINICAL_ROLES.items():
            assert getPermNames(Group.objects.get(name=name)) == set(perms)

    def test_roles_follow_the_permission_matrix(self):
        call_command("seed_clinical_roles", verbosity=0)
        roles = getSnapshot()

        # 2026-12-04: a case comes in by Import only; Front desk and Technologist
        # manage images, the radiologist only views them. Nobody holds add_instance
        # (the study upload endpoint is gone).
        read_only = {"app_ris.view_patient", "app_ris.view_order"}
        images = {
            "app_imaging.view_instance",
            "app_imaging.delete_instance",
            "app_imaging.change_study",
        }
        for perms in roles.values():
            assert "app_imaging.add_instance" not in perms
        # phase 4: the technologist sees annotations; the radiologist draws them
        annotations = {
            "app_imaging.add_annotation",
            "app_imaging.change_annotation",
            "app_imaging.delete_annotation",
        }
        # phase 7 (Sectra model): import by accession and the Mismatch worklist
        mismatch = {
            "app_imaging.import_images",
            "app_imaging.view_unmatchedstudy",
            "app_imaging.attach_unmatchedstudy",
        }
        assign = {"app_ris.assign_order"}
        assert roles["Technologist"] == read_only | images | mismatch | assign | {
            "app_imaging.view_annotation"
        }
        # phase 5: only the radiologist reports, signs and picks the export images
        reporting = {
            "app_report.view_reporttemplate",
            "app_report.view_report",
            "app_report.change_report",
            "app_report.sign_report",
            "app_report.add_reportaddendum",
            "app_exchange.view_exportselection",
            "app_exchange.change_exportselection",
        }
        # phase 6: the radiologist sends results; both see the demo receiver
        dispatch = {"app_exchange.view_dispatch", "app_exchange.add_dispatch"}
        receiver = {"app_receiver.view_receivermessage"}
        # the radiologist never uploads or imports; change_order is for priority
        assert roles["Radiologist"] == (
            read_only
            | annotations
            | reporting
            | dispatch
            | receiver
            | assign
            | {
                "app_ris.change_order",
                "app_imaging.view_instance",
                "app_imaging.set_comparison_study",
                "app_imaging.view_annotation",
            }
        )
        assert not (mismatch | {"app_imaging.change_study"}) & roles["Radiologist"]
        assert receiver <= roles["Admin"]
        assert not any(perm.startswith("app_exchange.") for perm in roles["Admin"])
        # Admin's clinical permissions are the Mismatch worklist (only Admin
        # discards) and assigning; no patient, order or image read
        clinical = {
            perm
            for perm in roles["Admin"]
            if perm.startswith(("app_ris.", "app_imaging."))
        }
        assert clinical == mismatch | assign | {"app_imaging.delete_unmatchedstudy"}
        assert "app_imaging.delete_unmatchedstudy" not in roles["Technologist"]
        assert "app_imaging.delete_unmatchedstudy" not in roles["Radiologist"]
        # Front desk registers patients and orders, imports, fixes and assigns the
        # case; no admin permission and the only delete is an image
        assert roles["Front desk"] == (
            {
                "app_ris.view_patient",
                "app_ris.add_patient",
                "app_ris.change_patient",
                "app_ris.view_order",
                "app_ris.add_order",
                "app_ris.change_order",
            }
            | images
            | mismatch
            | assign
        )
        assert not any(
            perm.startswith(("app_auth.", "auth.")) for perm in roles["Front desk"]
        )
        assert {p for p in roles["Front desk"] if ".delete_" in p} == {
            "app_imaging.delete_instance"
        }

    def test_seed_idempotent(self):
        call_command("seed_clinical_roles", verbosity=0)
        first = getSnapshot()
        group_count = Group.objects.count()

        call_command("seed_clinical_roles", verbosity=0)

        assert getSnapshot() == first
        assert Group.objects.count() == group_count

    def test_seed_restores_a_lost_permission_and_drops_extras(self):
        call_command("seed_clinical_roles", verbosity=0)
        tech = Group.objects.get(name="Technologist")
        tech.permissions.remove(getPerm("view_order"))
        tech.permissions.add(getPerm("add_order"))

        call_command("seed_clinical_roles", verbosity=0)

        assert getPermNames(Group.objects.get(name="Technologist")) == set(
            CLINICAL_ROLES["Technologist"]
        )
        assert Group.objects.filter(name="Technologist").count() == 1
