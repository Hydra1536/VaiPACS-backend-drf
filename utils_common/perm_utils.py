from rest_framework.permissions import BasePermission
from rest_framework.settings import api_settings

from app_auth.enums import UserTypeEnum


def isAdminUser(user) -> bool:
    """The admin-area gate: superusers and user_type=admin."""
    return user.is_superuser or user.user_type == UserTypeEnum.ADMIN.value


class IsAdminPerms(BasePermission):
    """Gate to the admin area: admins and superusers."""

    def has_permission(self, request, view):
        return isAdminUser(request.user)


class HasRequiredPerms(BasePermission):
    """
    Checks `view.required_perms[<HTTP method>]` (Django permission names).
    Superusers pass (has_perms is always True for them). A method the view
    implements but doesn't map is denied, so a forgotten entry fails closed.
    Permissions come from the DB per request, so role changes apply immediately.
    """

    def has_permission(self, request, view):
        method = request.method
        if method == "OPTIONS":  # metadata only; the gate above still applies
            return True
        if method == "HEAD":  # Django serves HEAD with the GET handler
            method = "GET"
        if not hasattr(view, method.lower()):
            return True  # not implemented: let DRF return 405
        required = getattr(view, "required_perms", {}).get(method)
        if not required:
            return False
        return request.user.has_perms(required)


def appendPerms(*custom_perms):
    """
    Return a tuple of permission‐classes consisting of:
      - all classes in DEFAULT_PERMISSION_CLASSES (from settings.py)
      - followed by any classes passed in as *custom_perms.

    Usage in a view:
        permission_classes = default_plus_custom_perms(IsOwner, IsAdminPerms)
    """
    return tuple(api_settings.DEFAULT_PERMISSION_CLASSES) + tuple(custom_perms)


def getDefaultPerms():
    return tuple(api_settings.DEFAULT_PERMISSION_CLASSES)
