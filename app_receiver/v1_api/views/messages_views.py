import logging

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from rest_framework import status

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import extendSchema, getSwaggerErrorResponse
from app_receiver.models import ReceiverMessage
from app_receiver.utils import FetchError, ReceiverAdminBaseAPIView, fetchShared
from app_receiver.v1_api.serializers import (
    ReceivedManifestSerializer,
    ReceiverMessageDetailSerializer,
    ReceiverMessageListItemSerializer,
)
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
)
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerQueryParamsSerializer,
    getSwaggerSuccessResponseSerializer,
)

logger = logging.getLogger(__name__)

MESSAGES_SWAGGER_TAGS = ["receiver - messages (demo)"]
VIEW_RECEIVER_MESSAGE = "app_receiver.view_receivermessage"
MESSAGE_NOT_FOUND_MSG = "Message not found"
LINK_EXPIRED_MSG = "The shared images link has expired."
LINK_FETCH_FAILED_MSG = "Couldn't read the shared images. Try again."
# getattr: app_audit/actions.py gets the receiver constants from the exchange work
RECEIVER_MESSAGE_VIEW = getattr(
    audit_actions, "RECEIVER_MESSAGE_VIEW", "receiver.message_view"
)
MESSAGE_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No message with this id", MESSAGE_NOT_FOUND_MSG, "not_found"
)
LINK_SWAGGER_RESPONSES = {
    404: getSwaggerErrorResponse(
        "No message with this id, or it carries no image link",
        MESSAGE_NOT_FOUND_MSG,
        "not_found",
    ),
    410: getSwaggerErrorResponse(
        "The sender's link has expired (or, for an image, has no image n: the "
        "sender answers both with the same 404)",
        LINK_EXPIRED_MSG,
        "link_expired",
    ),
    502: getSwaggerErrorResponse(
        "The sender couldn't be reached or answered badly",
        LINK_FETCH_FAILED_MSG,
        "link_fetch_failed",
    ),
}


def getMessageLink(pk):
    """The message's share link, or None (no message, or none sent)."""
    return (
        ReceiverMessage.objects.filter(pk=pk, manifest_url__isnull=False)
        .values_list("manifest_url", flat=True)
        .first()
    )


def getFetchErrorResponse(error, message_id):
    """An expired link is 410 link_expired; anything else 502 link_fetch_failed."""
    logger.info("receiver link fetch: message=%s error=%s", message_id, error.code)
    if error.code == "link_expired":
        return getErrorResponse(LINK_EXPIRED_MSG, "link_expired", status.HTTP_410_GONE)
    return getErrorResponse(
        LINK_FETCH_FAILED_MSG, "link_fetch_failed", status.HTTP_502_BAD_GATEWAY
    )


class ReceiverMessageListView(ReceiverAdminBaseAPIView):
    required_perms = {
        "GET": [VIEW_RECEIVER_MESSAGE],
    }

    @extendSchema(
        tags=MESSAGES_SWAGGER_TAGS,
        operation_id="receiver_v1_admin_messages_list",
        summary="Received messages (demo receiver)",
        description=(
            "Newest first, no search. De-identified data only, so reads aren't "
            "audited; `has_images` says the message carries a share link."
        ),
        parameters=[getSwaggerQueryParamsSerializer()],
        responses={
            200: getSwaggerPaginatedResponseSerializer(
                ReceiverMessageListItemSerializer
            )
        },
    )
    def get(self, request):
        messages = ReceiverMessage.objects.order_by("-received_at", "-id")
        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(messages, request)
        return paginator.get_paginated_response(
            ReceiverMessageListItemSerializer(page, many=True).data
        )


class ReceiverMessageDetailView(ReceiverAdminBaseAPIView):
    required_perms = {
        "GET": [VIEW_RECEIVER_MESSAGE],
    }

    @extendSchema(
        tags=MESSAGES_SWAGGER_TAGS,
        summary="Received message (demo receiver)",
        description=(
            "Every parsed field: header, `comparison_exam_year` (null = no "
            "comparison study), `clinical_info`, `report_sections` with addenda "
            "last, `has_images` (read them through `.../manifest`) and `raw`, one "
            "segment per line with the share token masked. Audited "
            "(`receiver.message_view`)."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(ReceiverMessageDetailSerializer),
            404: MESSAGE_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        message = ReceiverMessage.objects.filter(pk=pk).first()
        if message is None:
            return getNotFoundResponse(MESSAGE_NOT_FOUND_MSG)
        data = ReceiverMessageDetailSerializer(message).data
        recordAudit(
            request,
            RECEIVER_MESSAGE_VIEW,
            category=AuditCategory.READ,
            target=message,
        )
        return getSuccessResponse("Received message", data)


class ReceiverManifestView(ReceiverAdminBaseAPIView):
    required_perms = {
        "GET": [VIEW_RECEIVER_MESSAGE],
    }

    @extendSchema(
        tags=MESSAGES_SWAGGER_TAGS,
        summary="Shared images of a message (demo receiver)",
        description=(
            "Reads the message's share link server-side (SSRF-guarded) and returns "
            "its manifest, whitelisted: the series (current study first) with export "
            "UIDs, descriptions and the images numbered `n` 1..count, each with its "
            "size and annotations. No URLs: open image `n` through `.../instances/n`. "
            "Nothing is stored. 410 `link_expired` once the sender's link expired."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(ReceivedManifestSerializer),
            **LINK_SWAGGER_RESPONSES,
        },
    )
    def get(self, request, pk):
        link = getMessageLink(pk)
        if link is None:
            return getNotFoundResponse(MESSAGE_NOT_FOUND_MSG)
        try:
            manifest = fetchShared(link, "manifest")
        except FetchError as error:
            return getFetchErrorResponse(error, pk)
        return getSuccessResponse(
            "Shared images", ReceivedManifestSerializer(manifest).data
        )


class ReceiverInstanceView(ReceiverAdminBaseAPIView):
    required_perms = {
        "GET": [VIEW_RECEIVER_MESSAGE],
    }

    def perform_content_negotiation(self, request, force=False):
        # a DICOM Accept header must not turn the file into a 406
        return super().perform_content_negotiation(request, force=True)

    @extendSchema(
        tags=MESSAGES_SWAGGER_TAGS,
        summary="One shared image as DICOM (demo receiver)",
        description=(
            "Image `n` of the message's manifest, read through the share link "
            "server-side and passed on as the sender streamed it (de-identified "
            "DICOM), `Cache-Control: no-store`, `nosniff`. Nothing is stored."
        ),
        responses={
            (200, "application/dicom"): OpenApiTypes.BINARY,
            **LINK_SWAGGER_RESPONSES,
        },
    )
    def get(self, request, pk, n):
        link = getMessageLink(pk)
        if link is None:
            return getNotFoundResponse(MESSAGE_NOT_FOUND_MSG)
        try:
            dicom = fetchShared(f"{link}/instances/{n}", "instance")
        except FetchError as error:
            return getFetchErrorResponse(error, pk)
        response = HttpResponse(dicom, content_type="application/dicom")
        response["X-Content-Type-Options"] = "nosniff"
        return response
