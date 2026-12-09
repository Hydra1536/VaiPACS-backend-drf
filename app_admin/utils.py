from django.contrib.auth.models import Permission
from django.db.models import Q
from rest_framework import status

from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit

from utils_common.response_utils import getErrorResponse
from app_conf.swagger_conf import getSwaggerErrorResponse

USER_NOT_FOUND_MSG = "User not found"
USER_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No user with this id", USER_NOT_FOUND_MSG, "not_found"
)


def getUserNotFoundResponse():
    return getErrorResponse(USER_NOT_FOUND_MSG, "not_found", status.HTTP_404_NOT_FOUND)


# ------------------ roles and permissions (docs/agents/security.md) ------------------


def getPermName(permission) -> str:
    """Permission object -> "app_label.codename"."""
    return f"{permission.content_type.app_label}.{permission.codename}"


def getRolePermNames(role) -> set[str]:
    return {getPermName(permission) for permission in role.permissions.all()}


def getUnheldPerms(user, perm_names) -> list[str]:
    """Permissions the user doesn't hold (none for superusers)."""
    return sorted(perm for perm in perm_names if not user.has_perm(perm))


def canManageRole(user, role) -> bool:
    """G2: only roles whose permissions the user holds in full."""
    return not getUnheldPerms(user, getRolePermNames(role))


def getPermissionObjects(perm_names):
    """Permission objects for "app_label.codename" names (already validated)."""
    query = Q(pk__in=[])
    for perm_name in perm_names:
        app_label, codename = perm_name.split(".")
        query |= Q(content_type__app_label=app_label, codename=codename)
    return list(Permission.objects.filter(query))


PERMISSION_NOT_HELD_MSG = "You can only grant permissions you hold yourself"
ROLE_NOT_MANAGEABLE_MSG = "You can't manage this role"
CANNOT_CHANGE_OWN_ROLES_MSG = "You can't change your own roles"
NOT_AN_ADMIN_MSG = "Roles can only be given to admins"
ROLE_NAME_TAKEN_MSG = "A role with this name already exists"
ROLE_NOT_FOUND_MSG = "Role not found"


def getPermissionNotHeldResponse(perm_names):
    return getErrorResponse(
        f"{PERMISSION_NOT_HELD_MSG}: {', '.join(perm_names)}",
        "permission_not_held",
        status.HTTP_403_FORBIDDEN,
    )


def getRoleNotManageableResponse():
    return getErrorResponse(
        ROLE_NOT_MANAGEABLE_MSG, "role_not_manageable", status.HTTP_403_FORBIDDEN
    )


def getCannotChangeOwnRolesResponse():
    return getErrorResponse(
        CANNOT_CHANGE_OWN_ROLES_MSG,
        "cannot_change_own_roles",
        status.HTTP_403_FORBIDDEN,
    )


def getNotAnAdminResponse():
    return getErrorResponse(
        NOT_AN_ADMIN_MSG, "not_an_admin", status.HTTP_422_UNPROCESSABLE_ENTITY
    )


def getRoleNameTakenResponse():
    return getErrorResponse(
        ROLE_NAME_TAKEN_MSG, "role_name_taken", status.HTTP_409_CONFLICT
    )


def getRoleNotFoundResponse():
    return getErrorResponse(ROLE_NOT_FOUND_MSG, "not_found", status.HTTP_404_NOT_FOUND)


# ------------------ audit ------------------


def getListDiff(old, new) -> dict:
    """{"added": [...], "removed": [...]} between two collections of names."""
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
    }


def auditAdminFailed(request, action, reason, target=None, **details):
    """A blocked admin write (grant guards, cannot_delete_self)."""
    recordAudit(
        request,
        action,
        category=AuditCategory.WRITE,
        status=AuditStatus.FAILED,
        target=target,
        changes={"reason": reason, **details},
    )
