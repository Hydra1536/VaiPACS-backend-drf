from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import Count
from drf_spectacular.utils import OpenApiResponse
from rest_framework import status
from rest_framework.response import Response

from app_admin.utils import (
    CANNOT_CHANGE_OWN_ROLES_MSG,
    NOT_AN_ADMIN_MSG,
    PERMISSION_NOT_HELD_MSG,
    ROLE_NAME_TAKEN_MSG,
    ROLE_NOT_FOUND_MSG,
    ROLE_NOT_MANAGEABLE_MSG,
    USER_NOT_FOUND_SWAGGER_RESPONSE,
    auditAdminFailed,
    canManageRole,
    getCannotChangeOwnRolesResponse,
    getNotAnAdminResponse,
    getPermissionNotHeldResponse,
    getPermissionObjects,
    getRoleNameTakenResponse,
    getRoleNotFoundResponse,
    getListDiff,
    getRoleNotManageableResponse,
    getRolePermNames,
    getUnheldPerms,
    getUserNotFoundResponse,
)
from app_admin.v1_api.serializers import (
    PermissionModuleSerializer,
    RoleSerializer,
    RoleSummarySerializer,
    RoleWriteSerializer,
    UserRolesSerializer,
    UserRolesWriteSerializer,
)
from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import getChanges, recordAudit
from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from utils_common.base_views import AdminBaseAPIView
from utils_common.permission_catalogue import getPermissionCatalogue
from utils_common.response_utils import getSuccessResponse, getValidationErrorResponse
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerQueryParamsSerializer,
    getSwaggerSuccessResponseSerializer,
)

ROLES_SWAGGER_TAGS = ["app-admin - roles"]

PERMISSION_NOT_HELD = (
    f"{PERMISSION_NOT_HELD_MSG}: app_auth.delete_user",
    "permission_not_held",
)
ROLE_NOT_MANAGEABLE = (ROLE_NOT_MANAGEABLE_MSG, "role_not_manageable")
NOT_PERMITTED = (
    "You do not have permission to perform this action.",
    "permission_denied",
)

CREATE_ROLE_403 = getSwaggerErrorsResponse(
    "Missing the permission, or granting a permission you don't hold",
    NOT_PERMITTED,
    PERMISSION_NOT_HELD,
)
CHANGE_ROLE_403 = getSwaggerErrorsResponse(
    "Missing the permission, the role has permissions you don't hold, "
    "or granting a permission you don't hold",
    NOT_PERMITTED,
    ROLE_NOT_MANAGEABLE,
    PERMISSION_NOT_HELD,
)
DELETE_ROLE_403 = getSwaggerErrorsResponse(
    "Missing the permission, or the role has permissions you don't hold",
    NOT_PERMITTED,
    ROLE_NOT_MANAGEABLE,
)
USER_ROLES_403 = getSwaggerErrorsResponse(
    "Missing the permission, your own roles, a superuser's roles, or a role with "
    "permissions you don't hold",
    NOT_PERMITTED,
    (CANNOT_CHANGE_OWN_ROLES_MSG, "cannot_change_own_roles"),
    ROLE_NOT_MANAGEABLE,
)
ROLE_NAME_TAKEN_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "Role name already used (case-insensitive)", ROLE_NAME_TAKEN_MSG, "role_name_taken"
)
ROLE_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No role with this id", ROLE_NOT_FOUND_MSG, "not_found"
)


def auditRolesChangeFailed(request, user, reason):
    auditAdminFailed(request, audit_actions.USER_ROLES_CHANGE, reason, target=user)


def getRoleQueryset():
    return (
        Group.objects.annotate(user_count=Count("user", distinct=True))
        .prefetch_related("permissions__content_type")
        .order_by("id")
    )


def getRoleData(role_id):
    return RoleSerializer(getRoleQueryset().get(pk=role_id)).data


def isRoleNameTaken(name, exclude_id=None):
    roles = Group.objects.filter(name__iexact=name)
    if exclude_id is not None:
        roles = roles.exclude(pk=exclude_id)
    return roles.exists()


class PermissionCatalogueView(AdminBaseAPIView):
    required_perms = {
        "GET": ["auth.view_group"],
    }

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="List grantable permissions by module",
        description=(
            "Modules and their actions (view / create / edit / delete / custom), each "
            "mapped to a permission name. Build the role editor from this."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(
                PermissionModuleSerializer, many=True
            )
        },
    )
    def get(self, request):
        return getSuccessResponse("Permission catalogue", getPermissionCatalogue())


class RoleListView(AdminBaseAPIView):
    required_perms = {
        "GET": ["auth.view_group"],
        "POST": ["auth.add_group"],
    }

    @extendSchema(
        # list and detail share a path prefix: name the list explicitly
        operation_id="app_admin_v1_roles_list",
        tags=ROLES_SWAGGER_TAGS,
        summary="List roles",
        description="Paginated roles with their permissions and member count.",
        parameters=[getSwaggerQueryParamsSerializer()],
        responses={200: getSwaggerPaginatedResponseSerializer(RoleSerializer)},
    )
    def get(self, request):
        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(getRoleQueryset(), request)
        return paginator.get_paginated_response(RoleSerializer(page, many=True).data)

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="Create a role",
        description=(
            "Create a role with a list of permissions (from `GET /permissions`). "
            "You can only grant permissions you hold yourself."
        ),
        request=RoleWriteSerializer,
        add_validation_errors=True,
        responses={
            201: getSwaggerSuccessResponseSerializer(RoleSerializer),
            403: CREATE_ROLE_403,
            409: ROLE_NAME_TAKEN_SWAGGER_RESPONSE,
        },
    )
    def post(self, request):
        serializer = RoleWriteSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        name = serializer.validated_data["name"]
        perm_names = serializer.validated_data["permissions"]

        unheld = getUnheldPerms(request.user, perm_names)  # G1
        if unheld:
            auditAdminFailed(
                request,
                audit_actions.ROLE_CREATE,
                "permission_not_held",
                permissions=unheld,
            )
            return getPermissionNotHeldResponse(unheld)
        if isRoleNameTaken(name):  # G7
            return getRoleNameTakenResponse()

        with transaction.atomic():
            role = Group.objects.create(name=name)
            role.permissions.set(getPermissionObjects(perm_names))
            recordAudit(
                request,
                audit_actions.ROLE_CREATE,
                category=AuditCategory.WRITE,
                target=role,
                changes={
                    "name": [None, name],
                    "permissions": getListDiff([], perm_names),
                },
            )
        return getSuccessResponse(
            "Role created", getRoleData(role.pk), status.HTTP_201_CREATED
        )


class RoleDetailView(AdminBaseAPIView):
    required_perms = {
        "GET": ["auth.view_group"],
        "PUT": ["auth.change_group"],
        "DELETE": ["auth.delete_group"],
    }

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="Retrieve a role",
        description="A role with its permissions and member count.",
        responses={
            200: getSwaggerSuccessResponseSerializer(RoleSerializer),
            404: ROLE_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        if not Group.objects.filter(pk=pk).exists():
            return getRoleNotFoundResponse()
        return getSuccessResponse("Role details", getRoleData(pk))

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="Update a role",
        description=(
            "Replace the role's name and its whole permission list. You can only edit "
            "roles whose permissions you all hold, and only grant permissions you hold."
        ),
        request=RoleWriteSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(RoleSerializer),
            403: CHANGE_ROLE_403,
            404: ROLE_NOT_FOUND_SWAGGER_RESPONSE,
            409: ROLE_NAME_TAKEN_SWAGGER_RESPONSE,
        },
    )
    def put(self, request, pk):
        role = Group.objects.filter(pk=pk).first()
        if role is None:
            return getRoleNotFoundResponse()
        if not canManageRole(request.user, role):  # G2
            auditAdminFailed(
                request, audit_actions.ROLE_UPDATE, "role_not_manageable", target=role
            )
            return getRoleNotManageableResponse()

        serializer = RoleWriteSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        name = serializer.validated_data["name"]
        perm_names = serializer.validated_data["permissions"]

        unheld = getUnheldPerms(request.user, perm_names)  # G1
        if unheld:
            auditAdminFailed(
                request,
                audit_actions.ROLE_UPDATE,
                "permission_not_held",
                target=role,
                permissions=unheld,
            )
            return getPermissionNotHeldResponse(unheld)
        if isRoleNameTaken(name, exclude_id=role.pk):  # G7
            return getRoleNameTakenResponse()

        changes = getChanges({"name": role.name}, {"name": name})
        perms_diff = getListDiff(getRolePermNames(role), perm_names)
        if perms_diff["added"] or perms_diff["removed"]:
            changes["permissions"] = perms_diff
        with transaction.atomic():
            role.name = name
            role.save(update_fields=["name"])
            role.permissions.set(getPermissionObjects(perm_names))
            if changes:
                recordAudit(
                    request,
                    audit_actions.ROLE_UPDATE,
                    category=AuditCategory.WRITE,
                    target=role,
                    changes=changes,
                )
        return getSuccessResponse("Role updated", getRoleData(role.pk))

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="Delete a role",
        description=(
            "Delete a role. Its members lose its permissions immediately. You can only "
            "delete roles whose permissions you all hold."
        ),
        responses={
            204: OpenApiResponse(description="Role deleted (empty body)"),
            403: DELETE_ROLE_403,
            404: ROLE_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def delete(self, request, pk):
        role = Group.objects.filter(pk=pk).first()
        if role is None:
            return getRoleNotFoundResponse()
        if not canManageRole(request.user, role):  # G2
            auditAdminFailed(
                request, audit_actions.ROLE_DELETE, "role_not_manageable", target=role
            )
            return getRoleNotManageableResponse()
        changes = {
            "name": [role.name, None],
            "permissions": getListDiff(getRolePermNames(role), []),
            "user_count": role.user_set.count(),
        }
        with transaction.atomic():  # audited first: afterwards the role has no id
            recordAudit(
                request,
                audit_actions.ROLE_DELETE,
                category=AuditCategory.WRITE,
                target=role,
                changes=changes,
            )
            role.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserRolesView(AdminBaseAPIView):
    required_perms = {
        "PUT": ["app_auth.assign_role"],
    }

    @extendSchema(
        tags=ROLES_SWAGGER_TAGS,
        summary="Set a user's roles",
        description=(
            "Replace all of an admin's roles with `role_ids`. You can't change your own "
            "roles or a superuser's, and every role added or removed must have only "
            "permissions you hold."
        ),
        request=UserRolesWriteSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(UserRolesSerializer),
            403: USER_ROLES_403,
            404: USER_NOT_FOUND_SWAGGER_RESPONSE,
            422: getSwaggerErrorResponse(
                "The user isn't an admin (field errors also use 422)",
                NOT_AN_ADMIN_MSG,
                "not_an_admin",
            ),
        },
    )
    def put(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if user is None:
            return getUserNotFoundResponse()
        if user.pk == request.user.pk:  # G3
            auditRolesChangeFailed(request, user, "cannot_change_own_roles")
            return getCannotChangeOwnRolesResponse()
        if user.is_superuser and not request.user.is_superuser:  # G5
            auditRolesChangeFailed(request, user, "role_not_manageable")
            return getRoleNotManageableResponse()
        if user.user_type != UserTypeEnum.ADMIN.value:  # G4
            auditRolesChangeFailed(request, user, "not_an_admin")
            return getNotAnAdminResponse()

        serializer = UserRolesWriteSerializer(data=request.data)
        if not serializer.is_valid():  # G8
            return getValidationErrorResponse(serializer.errors)
        new_roles = list(
            Group.objects.filter(pk__in=serializer.validated_data["role_ids"])
        )

        # G2: every role added or removed must be manageable by the requester
        current_roles = set(user.groups.all())
        changed_roles = current_roles.symmetric_difference(new_roles)
        if not all(canManageRole(request.user, role) for role in changed_roles):
            auditRolesChangeFailed(request, user, "role_not_manageable")
            return getRoleNotManageableResponse()

        roles_diff = getListDiff(
            [role.name for role in current_roles], [role.name for role in new_roles]
        )
        with transaction.atomic():
            user.groups.set(new_roles)
            if roles_diff["added"] or roles_diff["removed"]:
                recordAudit(
                    request,
                    audit_actions.USER_ROLES_CHANGE,
                    category=AuditCategory.WRITE,
                    target=user,
                    changes={"roles": roles_diff},
                )
        data = {
            "user_id": user.pk,
            "roles": RoleSummarySerializer(user.groups.order_by("id"), many=True).data,
        }
        return getSuccessResponse("User roles updated", data)
