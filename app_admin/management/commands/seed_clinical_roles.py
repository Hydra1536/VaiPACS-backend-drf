from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

# role -> exact permission set (docs/system-design-mid-level.md §6).
# Later phases append their permissions here.
CLINICAL_ROLES = {
    "Admin": [
        "app_auth.view_user",
        "app_auth.add_user",
        "app_auth.delete_user",
        "app_auth.assign_role",
        "auth.view_group",
        "auth.add_group",
        "auth.change_group",
        "auth.delete_group",
        "app_audit.view_auditlog",
        "app_receiver.view_receivermessage",  # the demo external system's tab
        # Sectra model (owner decision 2026-12-03): the Mismatch worklist (only Admin
        # discards) and assigning the reading physician. Admin does not import
        # (owner decision 2026-12-06: Front desk and Technologist do)
        "app_imaging.view_unmatchedstudy",
        "app_imaging.attach_unmatchedstudy",
        "app_imaging.delete_unmatchedstudy",
        "app_ris.assign_order",
    ],
    # 2026-12-04: a case comes in by Import only, done by Front desk or
    # Technologist, who then assign it to a radiologist
    "Front desk": [
        "app_ris.view_patient",
        "app_ris.add_patient",
        "app_ris.change_patient",
        "app_ris.view_order",
        "app_ris.add_order",
        "app_ris.change_order",
        "app_ris.assign_order",
        "app_imaging.view_instance",
        "app_imaging.delete_instance",
        "app_imaging.change_study",
        "app_imaging.import_images",
        "app_imaging.view_unmatchedstudy",
        "app_imaging.attach_unmatchedstudy",
    ],
    "Technologist": [
        "app_ris.view_patient",
        "app_ris.view_order",
        "app_ris.assign_order",
        "app_imaging.view_instance",
        "app_imaging.delete_instance",
        "app_imaging.change_study",
        "app_imaging.view_annotation",
        "app_imaging.import_images",
        "app_imaging.view_unmatchedstudy",
        "app_imaging.attach_unmatchedstudy",
    ],
    # never uploads (2026-12-04); change_order is for priority
    "Radiologist": [
        "app_ris.view_patient",
        "app_ris.view_order",
        "app_ris.change_order",
        "app_imaging.view_instance",
        "app_imaging.set_comparison_study",
        "app_imaging.view_annotation",
        "app_imaging.add_annotation",
        "app_imaging.change_annotation",
        "app_imaging.delete_annotation",
        "app_ris.assign_order",
        "app_report.view_reporttemplate",
        "app_report.view_report",
        "app_report.change_report",
        "app_report.sign_report",
        "app_report.add_reportaddendum",
        "app_exchange.view_exportselection",
        "app_exchange.change_exportselection",
        "app_exchange.view_dispatch",
        "app_exchange.add_dispatch",
        "app_receiver.view_receivermessage",
    ],
}


def getPermissionObjects(perm_names):
    wanted = set(perm_names)
    found = [
        permission
        for permission in Permission.objects.select_related("content_type")
        if f"{permission.content_type.app_label}.{permission.codename}" in wanted
    ]
    if len(found) != len(wanted):
        raise CommandError("Some role permissions don't exist yet: run migrate.")
    return found


class Command(BaseCommand):
    help = (
        "Create the clinical roles (Admin, Front desk, Technologist, Radiologist) "
        "with their exact permission sets. Idempotent."
    )

    @transaction.atomic
    def handle(self, *args, **options):
        for name, perm_names in CLINICAL_ROLES.items():
            role, created = Group.objects.get_or_create(name=name)
            role.permissions.set(getPermissionObjects(perm_names))
            self.stdout.write(f"{'Created' if created else 'Synced'} role {name}.")
        self.stdout.write(self.style.SUCCESS("Clinical roles ready."))
