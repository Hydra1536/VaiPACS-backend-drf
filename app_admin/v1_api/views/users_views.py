from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.db.models import Q

from app_admin.utils import (
    ROLE_NOT_MANAGEABLE_MSG,
    USER_NOT_FOUND_SWAGGER_RESPONSE,
    auditAdminFailed,
    canManageRole,
    getListDiff,
    getRoleNotManageableResponse,
    getUserNotFoundResponse,
)
from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import getChanges, getSnapshot, recordAudit
from app_admin.v1_api.serializers import (
    StaffCreateSerializer,
    UserListQuerySerializer,
    UserListSerializer,
)
from app_auth.enums import UserTypeEnum
from app_auth.models_cache import PasswordResetCache
from app_auth.utils import generateSecureRandomNumber
from app_conf.pagination_conf import CustomPageNumberPagination
from services.email_auth_services import sendPasswordResetTokenEmail
from utils_common.base_views import AdminBaseAPIView
from utils_common.search_utils import applySearch
from rest_framework.response import Response
from rest_framework import status
from app_auth.models import User

from drf_spectacular.utils import OpenApiResponse
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from utils_common.response_utils import (
    getErrorResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

CANNOT_DELETE_SELF_MSG = "You can't delete yourself."
EMAIL_TAKEN_MSG = "Email already exists"
# same code lifetime as the forgot-password flow (auth_views.ResetPasswordTokenView)
SET_PASSWORD_CODE_SECONDS = 300

ADMIN_USER_SWAGGER_TAGS = ["app-admin - users"]


class UsersView(AdminBaseAPIView):
    """
    Returns list of users.
    """

    required_perms = {
        "GET": ["app_auth.view_user"],
        "POST": ["app_auth.add_user"],
    }

    @extendSchema(
        # list and detail share a path prefix: name the list explicitly
        operation_id="app_admin_v1_users_list",
        tags=ADMIN_USER_SWAGGER_TAGS,
        summary="returns list of users.",
        description=(
            "Returns a paginated list of users. `search` (up to 80 characters): every "
            "word must appear (contains, case-insensitive) in the email, first or last "
            "name, phone, a role name, the status (Active/Inactive) or the last "
            "sign-in date (any common date format, day first; a year or month and "
            "year also work). Blank lists everyone."
        ),
        parameters=[UserListQuerySerializer],
        add_validation_errors=True,
        responses={200: getSwaggerPaginatedResponseSerializer(UserListSerializer)},
    )
    def get(self, request):
        query = UserListQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        search = query.validated_data.get("search")

        users = User.objects.prefetch_related("groups").order_by("id")
        if search:
            users = applySearch(
                users,
                search,
                text_fields=(
                    "email",
                    "first_name",
                    "last_name",
                    "phone",
                    "groups__name",
                ),
                date_fields=("last_login__date",),
                choice_fields=(("is_active", {True: "Active", False: "Inactive"}),),
            ).distinct()  # a user with two matching roles is one row
        paginator = CustomPageNumberPagination()
        paginator_query = paginator.paginate_queryset(users, request)
        serializer = UserListSerializer(
            paginator_query, many=True, context={"request": request}
        )
        return Response(
            paginator.get_paginated_response(serializer.data).data,
            status=status.HTTP_200_OK,
        )

    @extendSchema(
        tags=ADMIN_USER_SWAGGER_TAGS,
        summary="Create a staff account",
        description=(
            "Create a staff account (`user_type=admin`) with one or more roles and no "
            "password. The user is emailed a one-time code to set their password "
            "through `POST /auth/v1/reset-password`. Every role must have only "
            "permissions you hold."
        ),
        request=StaffCreateSerializer,
        add_validation_errors=True,
        responses={
            201: getSwaggerSuccessResponseSerializer(UserListSerializer),
            403: getSwaggerErrorsResponse(
                "Missing the permission, or a role has permissions you don't hold",
                (
                    "You do not have permission to perform this action.",
                    "permission_denied",
                ),
                (ROLE_NOT_MANAGEABLE_MSG, "role_not_manageable"),
            ),
            409: getSwaggerErrorResponse(
                "Email already registered", EMAIL_TAKEN_MSG, "email_taken"
            ),
        },
    )
    def post(self, request):
        serializer = StaffCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data
        roles = list(Group.objects.filter(pk__in=data["role_ids"]))

        # G2: only roles whose permissions the requester holds in full
        if not all(canManageRole(request.user, role) for role in roles):
            auditAdminFailed(request, audit_actions.USER_CREATE, "role_not_manageable")
            return getRoleNotManageableResponse()

        email_taken = getErrorResponse(
            EMAIL_TAKEN_MSG, "email_taken", status.HTTP_409_CONFLICT
        )
        if User.objects.filter(
            Q(email__iexact=data["email"]) | Q(username__iexact=data["email"])
        ).exists():
            return email_taken
        try:
            with transaction.atomic():
                user = User(
                    email=data["email"],
                    username=data["email"],
                    first_name=data["first_name"],
                    last_name=data["last_name"],
                    user_type=UserTypeEnum.ADMIN.value,
                    is_active=True,
                )
                user.set_unusable_password()  # the user sets it from the emailed code
                user.save()
                user.groups.set(roles)
                recordAudit(
                    request,
                    audit_actions.USER_CREATE,
                    category=AuditCategory.WRITE,
                    target=user,
                    changes={
                        "user_type": [None, user.user_type],
                        "roles": getListDiff([], [role.name for role in roles]),
                    },
                )
        except IntegrityError:  # a concurrent create with the same email
            return email_taken

        # the forgot-password flow's code and email (ResetPasswordTokenView)
        token = str(generateSecureRandomNumber(100000, 999999))
        PasswordResetCache(user.email).setToken(
            token, expire_time=SET_PASSWORD_CODE_SECONDS
        )
        sendPasswordResetTokenEmail.delay(
            subject="Set your password",
            template_name="emails/reset_pass.html",
            context={
                "first_name": user.first_name,
                "otp": token,
                "expire_time": SET_PASSWORD_CODE_SECONDS,
            },
            recipient_list=[user.email],
        )
        return getSuccessResponse(
            "Staff account created",
            UserListSerializer(user, context={"request": request}).data,
            status.HTTP_201_CREATED,
        )


class SingleUserView(AdminBaseAPIView):
    """
    Returns single user.
    """

    required_perms = {
        "GET": ["app_auth.view_user"],
        "DELETE": ["app_auth.delete_user"],
    }

    @extendSchema(
        tags=ADMIN_USER_SWAGGER_TAGS,
        summary="returns single user.",
        description="Returns single user.",
        responses={
            200: getSwaggerSuccessResponseSerializer(UserListSerializer),
            404: USER_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if user is None:
            return getUserNotFoundResponse()
        serializer = UserListSerializer(user, context={"request": request})
        return getSuccessResponse("User details", serializer.data)

    @extendSchema(
        tags=ADMIN_USER_SWAGGER_TAGS,
        summary="delete single user.",
        description="Delete single user.",
        responses={
            204: OpenApiResponse(description="User deleted (empty body)"),
            404: USER_NOT_FOUND_SWAGGER_RESPONSE,
            422: getSwaggerErrorResponse(
                "Admins can't delete their own account",
                CANNOT_DELETE_SELF_MSG,
                "cannot_delete_self",
            ),
        },
    )
    def delete(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if user is None:
            return getUserNotFoundResponse()
        if user == request.user:
            auditAdminFailed(
                request, audit_actions.USER_DELETE, "cannot_delete_self", target=user
            )
            return getErrorResponse(
                CANNOT_DELETE_SELF_MSG,
                "cannot_delete_self",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        deleted = getSnapshot(user, ["email", "user_type", "is_superuser"])
        with transaction.atomic():  # audited first: afterwards the user has no id
            recordAudit(
                request,
                audit_actions.USER_DELETE,
                category=AuditCategory.WRITE,
                target=user,
                changes=getChanges(deleted, {}),
            )
            user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
