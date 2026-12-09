import logging
import secrets

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse
from rest_framework import status

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit
from app_conf.swagger_conf import extendSchema, getSwaggerErrorResponse
from app_receiver.hl7 import Hl7ParseError, buildAck, parseOru
from app_receiver.models import ReceiverMessage
from utils_common.base_views import PublicBaseAPIView
from utils_common.response_utils import getErrorResponse

logger = logging.getLogger(__name__)

INBOX_SWAGGER_TAGS = ["receiver - inbox (demo)"]
MAX_MESSAGE_BYTES = 1024 * 1024
CONTENT_TYPES = ("application/hl7-v2", "text/plain")
ACK_CONTENT_TYPE = "text/plain; charset=utf-8"
KEY_INVALID_MSG = "Not authorised."
TOO_LARGE_MSG = "The message is larger than 1 MB."
UNSUPPORTED_TYPE_MSG = "Send the message as application/hl7-v2 or text/plain."
# getattr: app_audit/actions.py gets the receiver constants from the exchange work
RECEIVER_MESSAGE_RECEIVED = getattr(
    audit_actions, "RECEIVER_MESSAGE_RECEIVED", "receiver.message_received"
)
MESSAGE_FIELDS = (
    "control_id",
    "message_type",
    "result_status",
    "pseudonym_code",
    "pseudonym_name",
    "sex",
    "accession",
    "procedure",
    "age_band",
    "exam_year",
    "report_year",
    "comparison_exam_year",
    "clinical_info",
    "report_sections",
    "manifest_url",
)


def getAckResponse(code, status_code, control_id="", app="", facility=""):
    return HttpResponse(
        buildAck(control_id, code, app, facility),
        content_type=ACK_CONTENT_TYPE,
        status=status_code,
    )


def isInboxKeyValid(request):
    """Constant-time compare; an unset key rejects everything (fail closed)."""
    expected = getattr(settings, "RECEIVER_INBOX_API_KEY", "") or ""
    given = request.headers.get("X-Receiver-Key", "")
    return bool(expected) and secrets.compare_digest(
        given.encode("utf-8"), expected.encode("utf-8")
    )


def storeMessage(parsed, raw):
    """The message (with its share link); None when MSH-10 was already received."""
    if ReceiverMessage.objects.filter(control_id=parsed["control_id"]).exists():
        return None  # the sender's retry: no unique-violation noise in the DB log
    try:
        with transaction.atomic():  # savepoint: a concurrent duplicate only undoes this
            message = ReceiverMessage.objects.create(
                raw=raw, **{field: parsed[field] for field in MESSAGE_FIELDS}
            )
    except IntegrityError:
        return None
    return message


class Hl7InboxView(PublicBaseAPIView):
    """The demo external system's HL7 inbox (ADR-5): API key, not a user login."""

    throttle_scope = "receiver_inbox"
    parser_classes: list = []  # the raw body is read as ER7 text

    def perform_content_negotiation(self, request, force=False):
        # an HL7 Accept header must not turn the reply into a 406
        return super().perform_content_negotiation(request, force=True)

    @extendSchema(
        tags=INBOX_SWAGGER_TAGS,
        summary="Receive an HL7 ORU^R01 (demo receiver)",
        description=(
            "Header `X-Receiver-Key` (compared in constant time; an unset key on the "
            "server rejects every request). Body: one ER7 message, "
            "`application/hl7-v2` or `text/plain`, at most 1 MB. Replies with an HL7 "
            "ACK as text: `MSA|AA|<MSH-10>` when stored, and also for an MSH-10 "
            "already received (no new row). A message that can't be parsed gets 400 "
            "with `MSA|AR`. A new message is audited (`receiver.message_received`). "
            "Only the share link is stored: the images are read through it when "
            "someone opens the message."
        ),
        request={
            "application/hl7-v2": OpenApiTypes.STR,
            "text/plain": OpenApiTypes.STR,
        },
        parameters=[
            OpenApiParameter(
                "X-Receiver-Key",
                str,
                OpenApiParameter.HEADER,
                required=True,
                description="The inbox API key",
            )
        ],
        add_400_common_errors=False,
        add_auth_errors=False,
        responses={
            (200, "text/plain"): OpenApiResponse(
                OpenApiTypes.STR, description="HL7 ACK with `MSA|AA`"
            ),
            (400, "text/plain"): OpenApiResponse(
                OpenApiTypes.STR, description="HL7 ACK with `MSA|AR`: not parseable"
            ),
            401: getSwaggerErrorResponse(
                "Missing or wrong `X-Receiver-Key`",
                KEY_INVALID_MSG,
                "receiver_key_invalid",
            ),
            413: getSwaggerErrorResponse(
                "Body over 1 MB", TOO_LARGE_MSG, "message_too_large"
            ),
            415: getSwaggerErrorResponse(
                "Not application/hl7-v2 or text/plain",
                UNSUPPORTED_TYPE_MSG,
                "unsupported_media_type",
            ),
        },
    )
    def post(self, request):
        if not isInboxKeyValid(request):
            recordAudit(
                request,
                RECEIVER_MESSAGE_RECEIVED,
                category=AuditCategory.AUTH,
                status=AuditStatus.FAILED,
                changes={"reason": "receiver_key_invalid"},
            )
            return getErrorResponse(
                KEY_INVALID_MSG, "receiver_key_invalid", status.HTTP_401_UNAUTHORIZED
            )
        content_type = (request.content_type or "").split(";")[0].strip().lower()
        if content_type not in CONTENT_TYPES:
            return getErrorResponse(
                UNSUPPORTED_TYPE_MSG,
                "unsupported_media_type",
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            )
        length = request.META.get("CONTENT_LENGTH") or ""
        if length.isascii() and length.isdigit() and int(length) > MAX_MESSAGE_BYTES:
            return getErrorResponse(
                TOO_LARGE_MSG,
                "message_too_large",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        body = request.body
        if len(body) > MAX_MESSAGE_BYTES:
            return getErrorResponse(
                TOO_LARGE_MSG,
                "message_too_large",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        try:
            raw = body.decode("utf-8")
            parsed = parseOru(raw)
        except (UnicodeDecodeError, Hl7ParseError) as error:
            reason = getattr(error, "reason", "not_utf8")
            logger.info("hl7-inbox rejected: reason=%s", reason)  # a code, never text
            return getAckResponse(
                "AR",
                status.HTTP_400_BAD_REQUEST,
                getattr(error, "control_id", ""),
                getattr(error, "sending_app", ""),
                getattr(error, "sending_facility", ""),
            )

        with transaction.atomic():
            message = storeMessage(parsed, raw)
            if message is not None:
                recordAudit(
                    request,
                    RECEIVER_MESSAGE_RECEIVED,
                    category=AuditCategory.WRITE,
                    target=message,
                    changes={
                        "result_status": message.result_status,
                        "has_images": message.manifest_url is not None,
                    },
                )
        # a duplicate MSH-10 (a retry of a delivered message) is acknowledged too
        return getAckResponse(
            "AA",
            status.HTTP_200_OK,
            parsed["control_id"],
            parsed["sending_app"],
            parsed["sending_facility"],
        )
