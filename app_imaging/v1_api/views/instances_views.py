import logging

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db import transaction
from django.http import FileResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse
from rest_framework import status
from rest_framework.response import Response

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_imaging.enums import InstanceStatusEnum
from app_imaging.models import Instance, Series
from app_imaging.utils import (
    WRITE_ERROR_MSGS,
    getStudyWriteError,
    hasReadyInstances,
    lockStudy,
    markStudyIncomplete,
    setOrderStatus,
)
from app_imaging.v1_api.serializers import (
    InstanceListItemSerializer,
    InstanceListQuerySerializer,
)
from app_ris.enums import OrderStatusEnum
from app_ris.utils import RisBaseAPIView
from utils_common.response_utils import (
    getNotFoundResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import getSwaggerPaginatedResponseSerializer

logger = logging.getLogger(__name__)

INSTANCES_SWAGGER_TAGS = ["imaging - instances"]
SERIES_NOT_FOUND_MSG = "Series not found"
INSTANCE_NOT_FOUND_MSG = "Image not found"
INVALID_DICOM_MSG = "This isn't a DICOM Part 10 file."
INSTANCE_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No image with this id", INSTANCE_NOT_FOUND_MSG, "not_found"
)
SERIES_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No series with this id", SERIES_NOT_FOUND_MSG, "not_found"
)

VIEW_INSTANCE = "app_imaging.view_instance"
DELETE_INSTANCE = "app_imaging.delete_instance"


def getFileTooLargeMsg():
    return f"File is larger than {settings.DICOM_MAX_FILE_MB} MB."


class InstancePagination(CustomPageNumberPagination):
    # the viewer manifest comes in one call for any realistic series
    page_size = 1000
    max_page_size = 1000


class SeriesInstancesView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_INSTANCE],
    }

    @extendSchema(
        operation_id="imaging_v1_admin_series_instances_list",
        tags=INSTANCES_SWAGGER_TAGS,
        summary="Images of a series",
        description=(
            "Non-deleted images ordered by `sort_key` (Instance Number), with status "
            "and reject reason; filter with `status`. `fields=viewer` is the viewer "
            "manifest: ready images only, and the open is audited (`series.view`) "
            "once per call. Up to 1000 per page."
        ),
        parameters=[InstanceListQuerySerializer],
        add_validation_errors=True,
        responses={
            200: getSwaggerPaginatedResponseSerializer(InstanceListItemSerializer),
            404: SERIES_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        series = Series.objects.filter(pk=pk).first()
        if series is None:
            return getNotFoundResponse(SERIES_NOT_FOUND_MSG)
        query = InstanceListQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        filters = query.validated_data
        viewer = filters.get("fields") == "viewer"

        instances = Instance.objects.filter(series=series, deleted_at__isnull=True)
        if viewer:
            instances = instances.filter(status=InstanceStatusEnum.READY.value)
        elif filters.get("status"):
            instances = instances.filter(status=filters["status"])
        instances = instances.order_by("sort_key", "created_at", "id")

        paginator = InstancePagination()
        page = paginator.paginate_queryset(instances, request)
        if viewer:
            recordAudit(
                request,
                audit_actions.SERIES_VIEW,
                category=AuditCategory.READ,
                target=series,
            )
        return paginator.get_paginated_response(
            InstanceListItemSerializer(page, many=True).data
        )


class InstanceDeleteView(RisBaseAPIView):
    required_perms = {
        "DELETE": [DELETE_INSTANCE],
    }

    @extendSchema(
        tags=INSTANCES_SWAGGER_TAGS,
        summary="Delete an image",
        description=(
            "Soft delete; the stored files stay until the retention purge. If a "
            "`ready_for_read` study loses its last ready image, the order goes back "
            "to `images_uploading`."
        ),
        responses={
            204: OpenApiResponse(description="Deleted"),
            404: INSTANCE_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "The order is cancelled or the report is signed",
                (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
                (WRITE_ERROR_MSGS["series_locked"], "series_locked"),
            ),
        },
    )
    def delete(self, request, pk):
        study_id = (
            Instance.objects.filter(pk=pk, deleted_at__isnull=True)
            .values_list("study_id", flat=True)
            .first()
        )
        if study_id is None:
            return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)

        with transaction.atomic():
            study = lockStudy(study_id)
            blocked = getStudyWriteError(study, study.order)
            if blocked is not None:
                return blocked
            instance = Instance.objects.filter(pk=pk, deleted_at__isnull=True).first()
            if instance is None:  # deleted by someone else meanwhile
                return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)
            instance.deleted_at = timezone.now()
            instance.save(update_fields=["deleted_at", "updated_at"])
            changes = {"deleted": [False, True]}
            order = study.order
            if (
                order.status == OrderStatusEnum.READY_FOR_READ.value
                and not hasReadyInstances(study)
            ):
                changes["order_status"] = setOrderStatus(
                    order, OrderStatusEnum.IMAGES_UPLOADING.value
                )
                markStudyIncomplete(study)
            recordAudit(
                request,
                audit_actions.INSTANCE_DELETE,
                category=AuditCategory.WRITE,
                target=instance,
                changes=changes,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class InstanceFileBaseView(RisBaseAPIView):
    """A stored file of a ready image, streamed: one DB lookup."""

    required_perms = {
        "GET": [VIEW_INSTANCE],
    }
    key_field = ""
    content_type = ""

    def perform_content_negotiation(self, request, force=False):
        # an image Accept header must not turn the file into a 406
        return super().perform_content_negotiation(request, force=True)

    def getFileResponse(self, pk, on_found=None):
        row = (
            Instance.objects.filter(
                pk=pk,
                status=InstanceStatusEnum.READY.value,
                deleted_at__isnull=True,
            )
            .values_list(self.key_field, "series_id")
            .first()
        )
        if not row or not row[0]:
            return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)
        try:
            stored = default_storage.open(row[0], "rb")
        except OSError:
            logger.error("Image file missing for instance %s (%s)", pk, self.key_field)
            return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)
        if on_found is not None:
            on_found(row[1])
        response = FileResponse(stored, content_type=self.content_type)
        response["X-Content-Type-Options"] = "nosniff"
        return response  # RisBaseAPIView adds Cache-Control: no-store, private


NOT_READY_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No ready image with this id", INSTANCE_NOT_FOUND_MSG, "not_found"
)


class InstanceDicomView(InstanceFileBaseView):
    key_field = "dicom_key"
    content_type = "application/dicom"

    @extendSchema(
        tags=INSTANCES_SWAGGER_TAGS,
        summary="Image (DICOM)",
        description=(
            "The stored DICOM Part 10 file of a ready image (header rewritten to the "
            "order at upload), streamed, `Cache-Control: no-store`. Full PHI: staff "
            "only. Audited as `series.dicom_view`, once per user, series and "
            "5-minute window (the viewer fetches every slice)."
        ),
        responses={
            (200, "application/dicom"): OpenApiTypes.BINARY,
            404: NOT_READY_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        def audit(series_id):
            # one row per user, series and 5 minutes; cache.add only succeeds once
            if cache.add(f"audit:dicom-view:{request.user.pk}:{series_id}", 1, 300):
                recordAudit(
                    request,
                    audit_actions.SERIES_DICOM_VIEW,
                    category=AuditCategory.READ,
                    target=Series(pk=series_id),  # only its type and pk are stored
                )

        return self.getFileResponse(pk, on_found=audit)


class InstanceThumbnailView(InstanceFileBaseView):
    key_field = "thumb_key"
    content_type = "image/png"

    @extendSchema(
        tags=INSTANCES_SWAGGER_TAGS,
        summary="Thumbnail (PNG)",
        description="128 px (long edge) PNG of a ready image, `Cache-Control: no-store`.",
        responses={
            (200, "image/png"): OpenApiTypes.BINARY,
            404: NOT_READY_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        return self.getFileResponse(pk)
