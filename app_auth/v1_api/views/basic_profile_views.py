from rest_framework.views import APIView
from app_auth.v1_api.serializers import (
    UserModelSerializer,
    UserPermissionsSerializer,
)
from app_conf.swagger_conf import extendSchema
from utils_common.perm_utils import isAdminUser
from utils_common.permission_catalogue import getEffectiveModules, getEffectivePerms
from utils_common.response_utils import getSuccessResponse
from utils_common.swagger_utils import getSwaggerSuccessResponseSerializer


class GetUserBasicInfoAPIView(APIView):
    """
    GET /api/user/basic-info/
    Returns basic profile info for the authenticated user.
    """

    @extendSchema(
        summary="Get user's basic profile information",
        description="Returns first name, last name, email, and phone number of the authenticated user.",
        responses={
            200: getSwaggerSuccessResponseSerializer(UserModelSerializer),
        },
    )
    def get(self, request, *args, **kwargs):
        serializer = UserModelSerializer(request.user, context={"request": request})
        return getSuccessResponse("User details", serializer.data)


class UserPermissionsView(APIView):
    @extendSchema(
        summary="Get the logged-in user's admin permissions",
        description=(
            "What the user can do in the admin area, for showing or hiding UI: "
            "superusers get every permission, admins get their roles' permissions, "
            "other users get none. The API still checks every request. Refetch after "
            "a role change or a 403 `permission_denied`."
        ),
        responses={200: getSwaggerSuccessResponseSerializer(UserPermissionsSerializer)},
    )
    def get(self, request):
        user = request.user
        is_admin = isAdminUser(user)
        roles = user.groups.order_by("id").values("id", "name") if is_admin else []
        data = {
            "is_superuser": user.is_superuser,
            "is_admin": is_admin,
            "roles": list(roles),
            "permissions": getEffectivePerms(user),
            "modules": getEffectiveModules(user),
        }
        return getSuccessResponse("User permissions", data)
