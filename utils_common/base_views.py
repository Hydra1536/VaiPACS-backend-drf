from rest_framework.settings import api_settings
from rest_framework.views import APIView

from utils_common.perm_utils import HasRequiredPerms, IsAdminPerms


class AdminBaseAPIView(APIView):
    """
    Admins only: default auth/permissions (JWT + IsAuthenticated), the admin gate,
    and a Django permission per HTTP method, e.g.
        required_perms = {"GET": ["app_ris.view_order"]}
    Every permission must also be in its app's `permission_modules` (apps.py).
    """

    permission_classes = [IsAdminPerms, HasRequiredPerms]
    required_perms: dict[str, list[str]] = {}

    def get_permissions(self):
        default_permissions = [
            permission() for permission in api_settings.DEFAULT_PERMISSION_CLASSES
        ]
        custom_permissions = [permission() for permission in self.permission_classes]
        return default_permissions + custom_permissions


class PublicBaseAPIView(APIView):
    """Unauthenticated users: no authentication, no permissions.
    Never return PII or lists of user-submitted data from these views."""

    authentication_classes = []
    permission_classes = []
