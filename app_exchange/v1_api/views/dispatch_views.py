import hashlib
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter
from rest_framework import status

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_exchange.deid import DispatchBlockedError, deidentifyStudy, isSigned
from app_exchange.enums import Hl7StatusEnum
from app_exchange.hl7 import buildOru, newControlId
from app_exchange.models import Dispatch, Hl7Message, ShareToken
from app_exchange.utils import (
    getActiveDispatch,
    getManifestAnnotations,
    issueShareToken,
)
from app_exchange.v1_api.serializers import (
    DispatchCreateSerializer,
    DispatchPreviewSerializer,
    DispatchSerializer,
)
from app_exchange.v1_api.views.selection_views import (
    BURNED_IN_MSG,
    STUDY_NOT_FOUND_MSG,
    STUDY_NOT_FOUND_SWAGGER_RESPONSE,
)
from app_imaging.models import Study
from app_imaging.utils import getStudyQueryset, lockStudy
from app_report.utils import getReportQueryset
from app_ris.utils import RisBaseAPIView
from services.hl7_services import sendHl7Message
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerQueryParamsSerializer,
    getSwaggerSuccessResponseSerializer,
)

logger = logging.getLogger(__name__)

DISPATCH_SWAGGER_TAGS = ["exchange - dispatch"]
DISPATCH_NOT_FOUND_MSG = "Send record not found"
IDEMPOTENCY_KEY_MAX = 200
# code -> (message, HTTP status) (docs/system-design-low-level.md §5)
DISPATCH_ERRORS = {
    "report_not_signed": ("Sign the report before sending.", status.HTTP_409_CONFLICT),
    "dispatch_in_progress": (
        "A send is already in progress.",
        status.HTTP_409_CONFLICT,
    ),
    "already_dispatched": (
        "This report version was already sent. Add an addendum to send a "
        "corrected result.",
        status.HTTP_409_CONFLICT,
    ),
    "idempotency_conflict": (
        "This Idempotency-Key was already used for another study.",
        status.HTTP_409_CONFLICT,
    ),
    "dispatch_not_failed": (
        "Only a failed send can be retried.",
        status.HTTP_409_CONFLICT,
    ),
    "nothing_selected": (
        "Select at least one image to send.",
        status.HTTP_422_UNPROCESSABLE_ENTITY,
    ),
    "burned_in_image": (BURNED_IN_MSG, status.HTTP_422_UNPROCESSABLE_ENTITY),
    "attestation_required": (
        "Confirm the images and text contain no patient identifiers.",
        status.HTTP_422_UNPROCESSABLE_ENTITY,
    ),
    "pseudonym_exhausted": (
        "Couldn't prepare the export. Contact support.",
        status.HTTP_500_INTERNAL_SERVER_ERROR,
    ),
}
VIEW_DISPATCH = "app_exchange.view_dispatch"
ADD_DISPATCH = "app_exchange.add_dispatch"

IDEMPOTENCY_KEY_HEADER = OpenApiParameter(
    "Idempotency-Key",
    str,
    OpenApiParameter.HEADER,
    required=True,
    description=(
        f"A new unique string (e.g. a UUID, at most {IDEMPOTENCY_KEY_MAX} characters) "
        "per send attempt. Repeating it returns the dispatch already created (200) "
        "instead of sending again. Missing: 422."
    ),
)
DISPATCH_RESPONSE = getSwaggerSuccessResponseSerializer(DispatchSerializer)
DISPATCH_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No dispatch with this id", DISPATCH_NOT_FOUND_MSG, "not_found"
)


def getSwaggerDispatchErrors(description, *codes):
    return getSwaggerErrorsResponse(
        description, *((DISPATCH_ERRORS[code][0], code) for code in codes)
    )


PSEUDONYM_EXHAUSTED_SWAGGER_RESPONSE = getSwaggerDispatchErrors(
    "The pseudonym or export accession couldn't be created", "pseudonym_exhausted"
)


def getDispatchErrorResponse(code, study_id=None):
    if code == "pseudonym_exhausted":
        logger.error(
            "Pseudonym / export identity retries exhausted: study=%s", study_id
        )
    msg, status_code = DISPATCH_ERRORS[code]
    return getErrorResponse(msg, code, status_code)


def getDispatchQueryset():
    return Dispatch.objects.select_related("created_by", "message", "share_token")


def getDispatchData(dispatch_id):
    return DispatchSerializer(getDispatchQueryset().get(pk=dispatch_id)).data


def queueMessage(message_id):
    """Send after the commit; with no worker running it stays pending (decision 3)."""
    transaction.on_commit(lambda: sendHl7Message.delay(str(message_id)))


class DispatchPreviewView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_DISPATCH],
    }

    @extendSchema(
        tags=DISPATCH_SWAGGER_TAGS,
        summary="Send to external system: preview",
        description=(
            "Exactly what a send would put out, de-identified, in 4 parts: "
            "`current` and `comparison` (every series of each study with its "
            "ready and selected counts and the selected images; "
            "current images carry scrubbed annotations when included; the "
            "comparison part has the prior's exam year only, or the note \"No "
            'comparison study available"), `clinical_info` and the signed `report`. '
            "`counts` totals the selected images. `blockers` lists why Send is "
            "blocked (`nothing_selected`, `burned_in_image` with `instance_ids`); "
            "empty = "
            "ready. The `header` holds the patient's pseudonym, sex, age band and "
            "years; never a name, MRN, accession, full date or the date of birth. "
            "`highlights` mark the replaced spots. `annotation_count` is the number "
            "of annotations a send would put in the manifest now (0 when "
            "annotations are off). May create the patient's "
            "pseudonym and the study's export accession. Each read is audited."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(DispatchPreviewSerializer),
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerDispatchErrors(
                "The report isn't signed", "report_not_signed"
            ),
            500: PSEUDONYM_EXHAUSTED_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        study = getStudyQueryset().filter(pk=pk).first()
        if study is None:
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        report = getReportQueryset().filter(study=study).first()
        try:
            data = deidentifyStudy(study, report)
        except DispatchBlockedError as blocked:
            return getDispatchErrorResponse(blocked.code, study.pk)
        for blocker in data["blockers"]:
            blocker["msg"] = DISPATCH_ERRORS[blocker["code"]][0]
        # counted with the manifest's own builder so the number can't drift
        data["annotation_count"] = sum(
            len(getManifestAnnotations(image) or [])
            for series in data["current"]["series"]
            for image in series["images"]
        )
        recordAudit(
            request,
            audit_actions.DISPATCH_PREVIEW,
            category=AuditCategory.READ,
            target=study,
        )
        return getSuccessResponse(
            "Send to external system: preview", DispatchPreviewSerializer(data).data
        )


class DispatchListCreateView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_DISPATCH],
        "POST": [ADD_DISPATCH],
    }

    @extendSchema(
        # list and create share a path: name the list explicitly
        operation_id="exchange_v1_admin_studies_dispatches_list",
        tags=DISPATCH_SWAGGER_TAGS,
        summary="Sends to the external system of a study",
        description=(
            "Every send of the study, newest first, with its HL7 status (`pending`, "
            "`sent`, `acked`, `failed`), attempts, the last error code and when the "
            "image links expire. No patient data. Poll it while the newest is "
            "pending or sent."
        ),
        parameters=[getSwaggerQueryParamsSerializer(ref_name="DispatchListQuery")],
        responses={
            200: getSwaggerPaginatedResponseSerializer(DispatchSerializer),
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        dispatches = (
            getDispatchQueryset().filter(study_id=pk).order_by("-created_at", "-id")
        )
        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(dispatches, request)
        return paginator.get_paginated_response(
            DispatchSerializer(page, many=True).data
        )

    @extendSchema(
        tags=DISPATCH_SWAGGER_TAGS,
        summary="Send the result (HL7 ORU^R01)",
        description=(
            "Takes the de-identified snapshot (as the preview shows it), issues one "
            "short-lived share link (a manifest whose image URLs stream "
            "de-identified DICOM from PACS storage; nothing is copied), builds the "
            "HL7 message (one RP OBX with the link) and queues it "
            "(`pending`; a worker sends it, retries with backoff, and moves the order "
            "to `dispatched` on the ACK). Needs `attest_no_identifiers: true` and the "
            "`Idempotency-Key` header: the same key again returns the same dispatch "
            "(200). One send at a time per study (`dispatch_in_progress`). A report "
            "version already acknowledged returns `already_dispatched` unless the "
            "body has `resend: true` (Send again: a new dispatch, message and share "
            "link built from the current selection and annotations). Result status "
            "`F`, or `C` once an older report version went out (after an addendum). "
            "Audited as a disclosure (`dispatch.create`, `resend: true` when set)."
        ),
        parameters=[IDEMPOTENCY_KEY_HEADER],
        request=DispatchCreateSerializer,
        add_validation_errors=True,
        responses={
            201: DISPATCH_RESPONSE,
            200: DISPATCH_RESPONSE,
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerDispatchErrors(
                "Key used for another study, report not signed, a send in progress, "
                "or this report version already sent (without `resend: true`)",
                "idempotency_conflict",
                "report_not_signed",
                "dispatch_in_progress",
                "already_dispatched",
            ),
            422: getSwaggerDispatchErrors(
                "No attestation, nothing selected (at least 1 image) or a burned-in "
                "image (or a field error, `{msg, errors}`, e.g. no Idempotency-Key)",
                "attestation_required",
                "nothing_selected",
                "burned_in_image",
            ),
            500: PSEUDONYM_EXHAUSTED_SWAGGER_RESPONSE,
        },
    )
    def post(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        raw_key = request.headers.get("Idempotency-Key", "").strip()
        if not raw_key or len(raw_key) > IDEMPOTENCY_KEY_MAX:
            return getValidationErrorResponse(
                {
                    "Idempotency-Key": [
                        f"Send a unique key of at most {IDEMPOTENCY_KEY_MAX} "
                        "characters per send attempt."
                    ]
                }
            )
        serializer = DispatchCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        # hashed: the client's key is untrusted text
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()

        with transaction.atomic():
            # serialises sends of the study: the in-progress check can't race
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            existing = Dispatch.objects.filter(
                created_by=request.user, idempotency_key=key_hash
            ).first()
            if existing is not None:
                if existing.study_id != study.pk:
                    return getDispatchErrorResponse("idempotency_conflict")
                return getSuccessResponse(
                    "Already sent to the external system", getDispatchData(existing.pk)
                )
            report = getReportQueryset().filter(study=study).first()
            if not isSigned(report):
                return getDispatchErrorResponse("report_not_signed")
            if not serializer.validated_data["attest_no_identifiers"]:
                return getDispatchErrorResponse("attestation_required")
            resend = serializer.validated_data["resend"]
            blocked_code = getActiveDispatch(study, report.version, resend)
            if blocked_code is not None:
                return getDispatchErrorResponse(blocked_code)
            try:
                snapshot = deidentifyStudy(study, report)
            except DispatchBlockedError as blocked:
                return getDispatchErrorResponse(blocked.code, study.pk)
            if snapshot["blockers"]:
                return getDispatchErrorResponse(snapshot["blockers"][0]["code"])

            now = timezone.now()
            counts = snapshot["counts"]
            dispatch = Dispatch.objects.create(
                study=study,
                report_version=report.version,
                result_status=snapshot["header"]["result_status"],
                created_by=request.user,
                idempotency_key=key_hash,
                attested_at=now,
                image_count=sum(counts.values()),
            )
            token = issueShareToken(dispatch, snapshot)
            control_id = newControlId()
            message = Hl7Message.objects.create(
                dispatch=dispatch,
                control_id=control_id,
                body=buildOru(snapshot, token, control_id, now),
                next_attempt_at=now,
            )
            # the disclosure record: what went out, never the text or identifiers
            changes = {
                "result_status": dispatch.result_status,
                "report_version": dispatch.report_version,
                "counts": counts,
            }
            if resend:
                changes["resend"] = True
            recordAudit(
                request,
                audit_actions.DISPATCH_CREATE,
                category=AuditCategory.WRITE,
                target=dispatch,
                changes=changes,
            )
            queueMessage(message.pk)
        return getSuccessResponse(
            "Send to external system queued",
            getDispatchData(dispatch.pk),
            status.HTTP_201_CREATED,
        )


class DispatchRetryView(RisBaseAPIView):
    required_perms = {
        "POST": [ADD_DISPATCH],
    }

    @extendSchema(
        tags=DISPATCH_SWAGGER_TAGS,
        summary="Retry a failed send",
        description=(
            "Queues a `failed` dispatch again with the same HL7 message and control "
            "ID (the receiver de-duplicates it), a new attempt cycle, and its share "
            "link extended by `SHARE_TOKEN_TTL_HOURS`. Audited (`dispatch.retry`)."
        ),
        request=None,
        responses={
            200: DISPATCH_RESPONSE,
            404: DISPATCH_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerDispatchErrors(
                "Not failed, or another send of the study is in progress",
                "dispatch_not_failed",
                "dispatch_in_progress",
            ),
        },
    )
    def post(self, request, pk):
        dispatch = Dispatch.objects.filter(pk=pk).first()
        if dispatch is None:
            return getNotFoundResponse(DISPATCH_NOT_FOUND_MSG)
        with transaction.atomic():
            # the study first (as the send and the worker do), then the message
            lockStudy(dispatch.study_id)
            message = (
                Hl7Message.objects.select_for_update().filter(dispatch=dispatch).first()
            )
            if message is None:
                return getNotFoundResponse(DISPATCH_NOT_FOUND_MSG)
            if message.status != Hl7StatusEnum.FAILED.value:
                return getDispatchErrorResponse("dispatch_not_failed")
            in_flight = [Hl7StatusEnum.PENDING.value, Hl7StatusEnum.SENT.value]
            if Hl7Message.objects.filter(
                dispatch__study_id=dispatch.study_id, status__in=in_flight
            ).exists():
                return getDispatchErrorResponse("dispatch_in_progress")
            now = timezone.now()
            message.status = Hl7StatusEnum.PENDING.value
            message.attempts = 0
            message.last_error = None
            message.next_attempt_at = now
            message.save(
                update_fields=[
                    "status",
                    "attempts",
                    "last_error",
                    "next_attempt_at",
                    "updated_at",
                ]
            )
            ShareToken.objects.filter(dispatch=dispatch).update(
                expires_at=now + timedelta(hours=settings.SHARE_TOKEN_TTL_HOURS),
                updated_at=now,
            )
            recordAudit(
                request,
                audit_actions.DISPATCH_RETRY,
                category=AuditCategory.WRITE,
                target=dispatch,
                changes={
                    "status": [Hl7StatusEnum.FAILED.value, Hl7StatusEnum.PENDING.value]
                },
            )
            queueMessage(message.pk)
        return getSuccessResponse(
            "Send to external system queued again", getDispatchData(dispatch.pk)
        )
