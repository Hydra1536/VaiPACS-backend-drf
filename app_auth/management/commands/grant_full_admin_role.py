from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app_auth.enums import UserTypeEnum
from app_auth.models import User
from utils_common.permission_catalogue import getCataloguedPerms

FULL_ACCESS_ROLE = "Full access"


def getCataloguedPermissionObjects():
    perms = getCataloguedPerms()
    objects = [
        permission
        for permission in Permission.objects.select_related("content_type")
        if f"{permission.content_type.app_label}.{permission.codename}" in perms
    ]
    if len(objects) != len(perms):
        raise CommandError("Some catalogued permissions don't exist yet: run migrate.")
    return objects


class Command(BaseCommand):
    help = (
        f'Give an admin the "{FULL_ACCESS_ROLE}" role (every catalogued permission). '
        "Idempotent; also syncs the role with the current catalogue."
    )

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        user = User.objects.filter(email=options["email"]).first()
        if user is None:
            raise CommandError("No user with that email.")
        if user.user_type != UserTypeEnum.ADMIN.value:
            raise CommandError("Roles only apply to admins (user_type=admin).")

        role, _ = Group.objects.get_or_create(name=FULL_ACCESS_ROLE)
        role.permissions.set(getCataloguedPermissionObjects())
        user.groups.add(role)
        self.stdout.write(
            self.style.SUCCESS(f'Granted "{FULL_ACCESS_ROLE}" to {user.email}.')
        )
