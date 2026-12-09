from django.db.models import Case, Count, IntegerField, Q, Value, When

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import extendSchema
from app_ris.enums import (
    ORDER_STATUS_LABELS,
    PROCEDURE_LABELS,
    OrderStatusEnum,
    PriorityEnum,
)
from app_ris.models import Order
from app_ris.utils import RisBaseAPIView
from app_ris.v1_api.serializers import (
    WorklistQuerySerializer,
    WorklistResponseSerializer,
    WorklistRowSerializer,
)
from utils_common.response_utils import getValidationErrorResponse
from utils_common.search_utils import applySearch

# the UI labels: Sectra status words ("Ready to read", "Final"), priority values
WORKLIST_SEARCH_CHOICES = (
    ("procedure", PROCEDURE_LABELS),
    ("status", ORDER_STATUS_LABELS),
    ("priority", {value: value for value in PriorityEnum.getValues()}),
)

PRIORITY_RANK = Case(
    When(priority=PriorityEnum.STAT.value, then=Value(0)),
    When(priority=PriorityEnum.URGENT.value, then=Value(1)),
    default=Value(2),
    output_field=IntegerField(),
)


class WorklistPagination(CustomPageNumberPagination):
    page_size = 25
    max_page_size = 100


def getWorklistCounts(orders, user) -> dict:
    """The quick-filter chips over every page, in one query."""
    return orders.aggregate(
        stat=Count("id", filter=Q(priority=PriorityEnum.STAT.value)),
        urgent=Count("id", filter=Q(priority=PriorityEnum.URGENT.value)),
        ready_to_read=Count(
            "id", filter=Q(status=OrderStatusEnum.READY_FOR_READ.value)
        ),
        assigned_to_me=Count("id", filter=Q(assigned_to=user)),
        final=Count("id", filter=Q(status=OrderStatusEnum.REPORTED.value)),
    )


class WorklistView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_ris.view_order"],
    }

    @extendSchema(
        operation_id="ris_v1_admin_worklist_list",
        tags=["ris - worklist"],
        summary="Worklist",
        description=(
            "Orders sorted STAT, urgent, routine, then newest first. Filters: `status` "
            "(comma-separated), `priority`, `assigned=me` (your reading list), `from` "
            "/ `to` (order date), and `q` (2-80 characters): every word must appear "
            "(contains, case-insensitive) in the accession, RIS number, patient "
            "first or last name, MRN, procedure, status (Scheduled, Exam begun, "
            "Ready to read, Final, Sent, Cancelled), priority, reading physician "
            "name, patient date of birth or order date (any common date format, day "
            "first; a year or month and year also work). Filters combine; the order "
            "stays the same. `counts` holds the quick-filter chip totals over every "
            "page, with `q`, `from` and `to` applied but not `status`, `priority` or "
            "`assigned`. 25 per page, `page_size` up to 100. Rows carry no clinical "
            "indication. Send `q` from the app only; it's never logged."
        ),
        parameters=[WorklistQuerySerializer],
        add_validation_errors=True,
        responses={200: WorklistResponseSerializer},
    )
    def get(self, request):
        query = WorklistQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        filters = query.validated_data

        # a soft-deleted patient's orders leave the worklist with the patient
        orders = Order.objects.select_related("patient", "study", "assigned_to").filter(
            patient__deleted_at__isnull=True
        )
        if filters.get("from"):
            orders = orders.filter(created_at__date__gte=filters["from"])
        if filters.get("to"):
            orders = orders.filter(created_at__date__lte=filters["to"])
        if filters.get("q"):
            orders = applySearch(
                orders,
                filters["q"],
                text_fields=(
                    "accession_number",
                    "ris_number",
                    "patient__first_name",
                    "patient__last_name",
                    "patient__mrn",
                    "assigned_to__first_name",
                    "assigned_to__last_name",
                ),
                date_fields=("patient__birth_date", "created_at__date"),
                choice_fields=WORKLIST_SEARCH_CHOICES,
            )
        counts = getWorklistCounts(orders, request.user)
        if filters.get("status"):
            orders = orders.filter(status__in=filters["status"])
        if filters.get("priority"):
            orders = orders.filter(priority=filters["priority"])
        if filters.get("assigned") == "me":
            orders = orders.filter(assigned_to=request.user)
        orders = orders.annotate(priority_rank=PRIORITY_RANK).order_by(
            "priority_rank", "-created_at", "id"
        )

        paginator = WorklistPagination()
        page = paginator.paginate_queryset(orders, request)
        # PHI list read: record that a search happened, never the search text
        recordAudit(
            request,
            audit_actions.WORKLIST_VIEW,
            category=AuditCategory.READ,
            changes={
                "has_query": bool(filters.get("q")),
                "status": filters.get("status"),
                "priority": filters.get("priority"),
                "assigned": filters.get("assigned"),
                "from": str(filters["from"]) if filters.get("from") else None,
                "to": str(filters["to"]) if filters.get("to") else None,
                "page": filters.get("page", 1),
            },
        )
        response = paginator.get_paginated_response(
            WorklistRowSerializer(page, many=True).data
        )
        response.data["counts"] = counts
        return response
