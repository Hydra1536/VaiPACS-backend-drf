import hashlib
import json

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter
from rest_framework import status
from rest_framework.exceptions import PermissionDenied

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_conf.pagination_conf import CustomPageNumberPagination
from app_ris.enums import PRIORITY_EDITABLE_STATUSES, OrderStatusEnum
from app_ris.models import Order
from app_ris.utils import RisBaseAPIView, createOrder
from app_ris.v1_api.serializers import (
    OrderCancelSerializer,
    OrderCreateSerializer,
    OrderDetailSerializer,
    OrderUpdateSerializer,
    ReaderSerializer,
    WorklistRowSerializer,
)
from utils_common.perm_utils import isAdminUser
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

ORDERS_SWAGGER_TAGS = ["ris - orders"]
ORDER_NOT_FOUND_MSG = "Order not found"
ORDER_NOT_CANCELLABLE_MSG = "Only scheduled orders can be cancelled."
IDEMPOTENCY_CONFLICT_MSG = (
    "This Idempotency-Key was already used for a different order."
)
EDIT_CONFLICT_MSG = "Someone else changed this. Reload and try again."
PRIORITY_LOCKED_MSG = "The priority can't change once the order is final or cancelled."
# the Radiologist role's permission: who can be a reading physician
SIGN_REPORT = "app_report.sign_report"
ORDER_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No order with this id", ORDER_NOT_FOUND_MSG, "not_found"
)
IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
IDEMPOTENCY_KEY_HEADER = OpenApiParameter(
    "Idempotency-Key",
    str,
    OpenApiParameter.HEADER,
    required=False,
    description=(
        "Any unique string per order attempt (e.g. a UUID). Repeating it within 24 h "
        "returns the order already created (200) instead of creating another."
    ),
)


def getOrderQueryset():
    return Order.objects.select_related("patient", "created_by", "study", "assigned_to")


def isReadingPhysician(user) -> bool:
    """An active staff account that can sign reports (the Radiologist role)."""
    return user.is_active and isAdminUser(user) and user.has_perm(SIGN_REPORT)


def getReadingPhysicians():
    """Active staff holding sign_report through a role or directly: everyone the
    assign menu offers passes isReadingPhysician (superusers aren't offered)."""
    app_label, codename = SIGN_REPORT.split(".")
    sign = Permission.objects.filter(
        codename=codename, content_type__app_label=app_label
    )
    return (
        User.objects.filter(is_active=True, user_type=UserTypeEnum.ADMIN.value)
        .filter(Q(groups__permissions__in=sign) | Q(user_permissions__in=sign))
        .distinct()
        .order_by("first_name", "last_name", "id")
    )


def getOrderData(order_id):
    return OrderDetailSerializer(getOrderQueryset().get(pk=order_id)).data


def getBodyHash(body):
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, default=str).encode()
    ).hexdigest()


def getIdempotencyCacheKey(user, key):
    # hashed: the client's key is untrusted text of any length
    digest = hashlib.sha256(key.encode()).hexdigest()
    return f"ris:order-create:{user.pk}:{digest}"


class OrderCreateView(RisBaseAPIView):
    required_perms = {
        "POST": ["app_ris.add_order"],
    }

    @extendSchema(
        tags=ORDERS_SWAGGER_TAGS,
        summary="Place an order",
        description=(
            "Create a scheduled order with a new accession number "
            "`ACC-YYYYMMDD-NNNN` and a new RIS number `RIS-000123`. `procedure` "
            "(default `mri_brain_stroke`) decides the study's series; an unknown "
            "one is a 422. With `Idempotency-Key`, a repeat of the same key by the "
            "same user returns the first order with 200."
        ),
        parameters=[IDEMPOTENCY_KEY_HEADER],
        request=OrderCreateSerializer,
        add_validation_errors=True,
        responses={
            201: getSwaggerSuccessResponseSerializer(OrderDetailSerializer),
            200: getSwaggerSuccessResponseSerializer(OrderDetailSerializer),
            409: getSwaggerErrorResponse(
                "Idempotency-Key reused with a different body",
                IDEMPOTENCY_CONFLICT_MSG,
                "idempotency_conflict",
            ),
        },
    )
    def post(self, request):
        key = request.headers.get("Idempotency-Key", "").strip()
        cache_key = getIdempotencyCacheKey(request.user, key) if key else None
        body_hash = getBodyHash(request.data)
        if cache_key:
            stored = cache.get(cache_key)
            if stored and Order.objects.filter(pk=stored["order_id"]).exists():
                if stored["body_hash"] != body_hash:
                    return getErrorResponse(
                        IDEMPOTENCY_CONFLICT_MSG,
                        "idempotency_conflict",
                        status.HTTP_409_CONFLICT,
                    )
                return getSuccessResponse(
                    "Order already created", getOrderData(stored["order_id"])
                )

        serializer = OrderCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data
        with transaction.atomic():
            order = createOrder(
                patient=data["patient"],
                procedure=data["procedure"],
                priority=data["priority"],
                clinical_indication=data["clinical_indication"],
                referring_physician=data["referring_physician"],
                created_by=request.user,
            )
            recordAudit(
                request,
                audit_actions.ORDER_CREATE,
                category=AuditCategory.WRITE,
                target=order,
                changes={"priority": [None, order.priority]},
            )
        if cache_key:
            # shortcut: two requests racing with one key can both create; the UI
            # also blocks double submits. Upgrade to cache.add() + 409 if it matters.
            cache.set(
                cache_key,
                {"order_id": str(order.pk), "body_hash": body_hash},
                timeout=IDEMPOTENCY_TTL_SECONDS,
            )
        return getSuccessResponse(
            "Order created", getOrderData(order.pk), status.HTTP_201_CREATED
        )


class OrderDetailView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_ris.view_order"],
        # the body decides the rest: priority needs change_order, assigned_to
        # needs assign_order (checked in patch())
        "PATCH": ["app_ris.view_order"],
    }

    @extendSchema(
        tags=ORDERS_SWAGGER_TAGS,
        summary="Retrieve an order",
        description=(
            "An order with its clinical indication and patient. Each read is "
            "recorded in the audit log."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(OrderDetailSerializer),
            404: ORDER_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        order = getOrderQueryset().filter(pk=pk).first()
        if order is None:
            return getNotFoundResponse(ORDER_NOT_FOUND_MSG)
        recordAudit(
            request,
            audit_actions.ORDER_VIEW,
            category=AuditCategory.READ,
            target=order,
        )
        return getSuccessResponse("Order details", OrderDetailSerializer(order).data)

    @extendSchema(
        tags=ORDERS_SWAGGER_TAGS,
        summary="Change priority or reading physician",
        description=(
            "Send `version` plus `priority` and/or `assigned_to` (a user id; null "
            "unassigns). `priority` needs `app_ris.change_order` and an open order "
            "(scheduled, exam begun or ready to read; else 409 `priority_locked`). "
            "`assigned_to` needs `app_ris.assign_order`, and the user must be an "
            "active radiologist (can sign reports; else 422). A stale `version` is "
            "409 `edit_conflict`. Audited with before and after; no change, no "
            "version bump. Answers the worklist row (no birth date or clinical "
            "indication)."
        ),
        request=OrderUpdateSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(WorklistRowSerializer),
            404: ORDER_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "The order is closed for priority changes, or its version is stale",
                (PRIORITY_LOCKED_MSG, "priority_locked"),
                (EDIT_CONFLICT_MSG, "edit_conflict"),
            ),
        },
    )
    def patch(self, request, pk):
        if not Order.objects.filter(pk=pk).exists():
            return getNotFoundResponse(ORDER_NOT_FOUND_MSG)
        serializer = OrderUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data
        if "priority" in data and not request.user.has_perm("app_ris.change_order"):
            raise PermissionDenied()
        if "assigned_to" in data and not request.user.has_perm("app_ris.assign_order"):
            raise PermissionDenied()
        assignee = None
        if data.get("assigned_to") is not None:
            assignee = User.objects.filter(pk=data["assigned_to"]).first()
            if assignee is None or not isReadingPhysician(assignee):
                return getValidationErrorResponse(
                    {"assigned_to": ["Pick an active radiologist."]}
                )

        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=pk).first()
            if order is None:
                return getNotFoundResponse(ORDER_NOT_FOUND_MSG)
            if order.version != data["version"]:
                return getErrorResponse(
                    EDIT_CONFLICT_MSG, "edit_conflict", status.HTTP_409_CONFLICT
                )
            changes = {}
            if "priority" in data and data["priority"] != order.priority:
                if order.status not in PRIORITY_EDITABLE_STATUSES:
                    return getErrorResponse(
                        PRIORITY_LOCKED_MSG,
                        "priority_locked",
                        status.HTTP_409_CONFLICT,
                    )
                changes["priority"] = [order.priority, data["priority"]]
                order.priority = data["priority"]
            new_assignee_id = assignee.pk if assignee else None
            if "assigned_to" in data and new_assignee_id != order.assigned_to_id:
                # user ids only: names stay out of the audit row
                changes["assigned_to"] = [order.assigned_to_id, new_assignee_id]
                order.assigned_to = assignee
            if changes:
                order.version += 1
                order.save(
                    update_fields=["priority", "assigned_to", "version", "updated_at"]
                )
                recordAudit(
                    request,
                    audit_actions.ORDER_UPDATE,
                    category=AuditCategory.WRITE,
                    target=order,
                    changes=changes,
                )
        msg = "Order updated" if changes else "Nothing changed"
        # the row menu needs the row only: no birth date in this response
        row = getOrderQueryset().get(pk=order.pk)
        return getSuccessResponse(msg, WorklistRowSerializer(row).data)


class ReaderPagination(CustomPageNumberPagination):
    page_size = 100  # every radiologist in one call for any realistic department
    max_page_size = 100


class ReadersView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_ris.assign_order"],
    }

    @extendSchema(
        operation_id="ris_v1_admin_readers_list",
        tags=ORDERS_SWAGGER_TAGS,
        summary="Radiologists to assign",
        description=(
            "Active radiologists (staff who can sign reports) for the assign menu, "
            "by name: `id` and `name` only. Needs `app_ris.assign_order`, so Front "
            "desk and Technologists can assign without the user admin. 100 per page."
        ),
        responses={200: getSwaggerPaginatedResponseSerializer(ReaderSerializer)},
    )
    def get(self, request):
        paginator = ReaderPagination()
        page = paginator.paginate_queryset(getReadingPhysicians(), request)
        return paginator.get_paginated_response(ReaderSerializer(page, many=True).data)


class OrderCancelView(RisBaseAPIView):
    required_perms = {
        "POST": ["app_ris.change_order"],
    }

    @extendSchema(
        tags=ORDERS_SWAGGER_TAGS,
        summary="Cancel an order",
        description=(
            "Cancel a scheduled order with a reason. Send the `version` you last saw; "
            "if the order changed since, you get 409 `edit_conflict`."
        ),
        request=OrderCancelSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(OrderDetailSerializer),
            404: ORDER_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "The order isn't scheduled any more, or its version is stale",
                (ORDER_NOT_CANCELLABLE_MSG, "order_not_cancellable"),
                (EDIT_CONFLICT_MSG, "edit_conflict"),
            ),
        },
    )
    def post(self, request, pk):
        if not Order.objects.filter(pk=pk).exists():
            return getNotFoundResponse(ORDER_NOT_FOUND_MSG)
        serializer = OrderCancelSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=pk).first()
            if order is None:
                return getNotFoundResponse(ORDER_NOT_FOUND_MSG)
            if order.status != OrderStatusEnum.SCHEDULED.value:
                return getErrorResponse(
                    ORDER_NOT_CANCELLABLE_MSG,
                    "order_not_cancellable",
                    status.HTTP_409_CONFLICT,
                )
            if order.version != serializer.validated_data["version"]:
                return getErrorResponse(
                    EDIT_CONFLICT_MSG, "edit_conflict", status.HTTP_409_CONFLICT
                )
            order.status = OrderStatusEnum.CANCELLED.value
            order.cancel_reason = serializer.validated_data["reason"]
            order.version += 1
            order.save(
                update_fields=["status", "cancel_reason", "version", "updated_at"]
            )
            # no reason text: it can hold clinical details
            recordAudit(
                request,
                audit_actions.ORDER_CANCEL,
                category=AuditCategory.WRITE,
                target=order,
                changes={
                    "status": [
                        OrderStatusEnum.SCHEDULED.value,
                        OrderStatusEnum.CANCELLED.value,
                    ]
                },
            )
        return getSuccessResponse("Order cancelled", getOrderData(order.pk))
