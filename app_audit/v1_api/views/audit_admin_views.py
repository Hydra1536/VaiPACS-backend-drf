from django.contrib.auth.hashers import check_password

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditLog, AuditStatus
from app_audit.utils import getPurgeCutoff, purgeAuditLogs, recordAudit
from app_audit.v1_api.serializers import (
    AuditActionListResponseSerializer,
    AuditLogQuerySerializer,
    AuditLogSerializer,
    AuditPurgePreviewQuerySerializer,
    AuditPurgePreviewSerializer,
    AuditPurgeRequestSerializer,
    AuditPurgeResultSerializer,
)
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import extendSchema
from utils_common.base_views import AdminBaseAPIView
from utils_common.response_utils import getSuccessResponse, getValidationErrorResponse
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

AUDIT_SWAGGER_TAGS = ["audit - admin"]
WRONG_PASSWORD_MSG = "Invalid password"

# filter name -> queryset lookup (action is handled separately: exact or prefix)
EXACT_FILTERS = {
    "actor": "actor_id",
    "actor_email": "actor_email__icontains",
    "category": "category",
    "status": "status",
    "target_type": "target_type",
    "target_id": "target_id",
    "created_after": "created_at__gte",
    "created_before": "created_at__lte",
}


class AuditLogListView(AdminBaseAPIView):
    required_perms = {
        "GET": ["app_audit.view_auditlog"],
    }

    @extendSchema(
        tags=AUDIT_SWAGGER_TAGS,
        summary="List audit log rows",
        description=(
            "Newest first. Filter by actor, actor_email, action (exact, or a prefix "
            'ending in "." such as `role.`), category, status, target and date range.'
        ),
        parameters=[AuditLogQuerySerializer],
        add_validation_errors=True,
        responses={200: getSwaggerPaginatedResponseSerializer(AuditLogSerializer)},
    )
    def get(self, request):
        query = AuditLogQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        filters = query.validated_data

        logs = AuditLog.objects.all()  # Meta.ordering: newest first
        for name, lookup in EXACT_FILTERS.items():
            if name in filters:
                logs = logs.filter(**{lookup: filters[name]})
        action = filters.get("action")
        if action:
            if action.endswith("."):
                logs = logs.filter(action__startswith=action)
            else:
                logs = logs.filter(action=action)

        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(logs, request)
        return paginator.get_paginated_response(
            AuditLogSerializer(page, many=True).data
        )


class AuditActionListView(AdminBaseAPIView):
    required_perms = {
        "GET": ["app_audit.view_auditlog"],
    }

    @extendSchema(
        tags=AUDIT_SWAGGER_TAGS,
        summary="List audit action names",
        description="Every action name the API records, for filter dropdowns.",
        responses={
            200: AuditActionListResponseSerializer,
        },
    )
    def get(self, request):
        return getSuccessResponse("Audit actions", audit_actions.getAllActions())


class AuditPurgePreviewView(AdminBaseAPIView):
    required_perms = {
        "GET": ["app_audit.view_auditlog"],
    }

    @extendSchema(
        tags=AUDIT_SWAGGER_TAGS,
        summary="Preview an audit log purge",
        description=(
            "How many rows are older than `older_than_days` (at least 365, the "
            "default). Nothing is deleted."
        ),
        parameters=[AuditPurgePreviewQuerySerializer],
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(AuditPurgePreviewSerializer)
        },
    )
    def get(self, request):
        query = AuditPurgePreviewQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        days = query.validated_data["older_than_days"]
        cutoff = getPurgeCutoff(days)
        data = {
            "older_than_days": days,
            "cutoff": cutoff,
            "count": AuditLog.objects.filter(created_at__lt=cutoff).count(),
        }
        return getSuccessResponse(
            "Purge preview", AuditPurgePreviewSerializer(data).data
        )


class AuditPurgeView(AdminBaseAPIView):
    throttle_scope = "login"  # checks a password
    required_perms = {
        "POST": ["app_audit.delete_auditlog"],
    }

    @extendSchema(
        tags=AUDIT_SWAGGER_TAGS,
        summary="Purge old audit log rows",
        description=(
            "Delete rows older than `older_than_days` (at least 365, the default). "
            "Requires your current password. The purge itself is recorded as "
            "`auditlog.purge`, a new row that survives it."
        ),
        request=AuditPurgeRequestSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(AuditPurgeResultSerializer)
        },
    )
    def post(self, request):
        serializer = AuditPurgeRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        days = serializer.validated_data["older_than_days"]

        # Google-only accounts have no password, so they can't purge
        if not check_password(
            serializer.validated_data["password"], request.user.password
        ):
            recordAudit(
                request,
                audit_actions.AUDITLOG_PURGE,
                category=AuditCategory.WRITE,
                status=AuditStatus.FAILED,
                changes={"reason": "wrong_password", "older_than_days": days},
            )
            return getValidationErrorResponse({"password": [WRONG_PASSWORD_MSG]})

        cutoff = getPurgeCutoff(days)
        deleted = purgeAuditLogs(cutoff)
        data = AuditPurgeResultSerializer(
            {"older_than_days": days, "cutoff": cutoff, "deleted": deleted}
        ).data
        recordAudit(
            request,
            audit_actions.AUDITLOG_PURGE,
            category=AuditCategory.WRITE,
            changes=dict(data),
        )
        return getSuccessResponse("Audit logs purged", data)
