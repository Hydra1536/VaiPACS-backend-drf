from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiExample, OpenApiResponse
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
from app_imaging.enums import PROCEDURE_SERIES
from app_imaging.models import Series, Study
from app_imaging.utils import (
    WRITE_ERROR_MSGS,
    findPriorStudies,
    getExamDate,
    getMissingExpectedLabels,
    getStudyOverviewData,
    getStudyQueryset,
    getStudyWriteError,
    getWriteErrorResponse,
    hasReadyInstances,
    lockStudy,
    markStudyIncomplete,
    setOrderStatus,
)
from app_imaging.v1_api.serializers import (
    ComparisonUpdateSerializer,
    PriorStudySerializer,
    SeriesTagSerializer,
    StudyCompleteErrorSerializer,
    StudyOverviewSerializer,
    StudyStatusChangeSerializer,
)
from app_ris.enums import OrderStatusEnum
from app_ris.utils import RisBaseAPIView
from utils_common.response_utils import (
    getErrorBody,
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

STUDIES_SWAGGER_TAGS = ["imaging - studies"]
STUDY_NOT_FOUND_MSG = "Study not found"
COMPARISON_NOT_FOUND_MSG = "Comparison study not found"
EDIT_CONFLICT_MSG = "Someone else changed this. Reload and try again."
NOTHING_TO_COMPLETE_MSG = "Upload at least one image first."
COMPARISON_PATIENT_MISMATCH_MSG = (
    "The comparison study must belong to the same patient."
)
COMPARISON_NOT_PRIOR_MSG = "Pick an earlier study of this patient that has images."
EXPECTED_SERIES_MISSING_MSG = (
    "Tag every expected series, each with at least one ready image."
)
SERIES_NOT_FOUND_MSG = "Series not found"
SLOT_TAKEN_MSG = "Another series already has this tag."
SLOT_NOT_EXPECTED_MSG = "Not an expected series of this procedure."
STUDY_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No study with this id", STUDY_NOT_FOUND_MSG, "not_found"
)
STUDY_OVERVIEW_RESPONSE = getSwaggerSuccessResponseSerializer(StudyOverviewSerializer)
STATUS_CHANGE_409_RESPONSE = getSwaggerErrorsResponse(
    "Order cancelled, report signed, or stale `version`",
    (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
    (WRITE_ERROR_MSGS["series_locked"], "series_locked"),
    (EDIT_CONFLICT_MSG, "edit_conflict"),
)

VIEW_INSTANCE = "app_imaging.view_instance"
CHANGE_STUDY = "app_imaging.change_study"
SET_COMPARISON_STUDY = "app_imaging.set_comparison_study"


def getOverviewResponse(msg, study_id):
    return getSuccessResponse(
        msg,
        StudyOverviewSerializer(
            getStudyOverviewData(getStudyQueryset().get(pk=study_id))
        ).data,
    )


def getStatusChangeError(study, version):
    """409 for a cancelled order, a locked study or a stale version, else None."""
    blocked = getStudyWriteError(study, study.order)
    if blocked is not None:
        return blocked
    if version is not None and version != study.order.version:
        return getErrorResponse(
            EDIT_CONFLICT_MSG, "edit_conflict", status.HTTP_409_CONFLICT
        )
    return None


class StudyOverviewView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_INSTANCE],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Study overview",
        description=(
            "Study header (patient name and MRN, accession, RIS number, procedure, "
            "order status), the series of the order's procedure in display order "
            "with image counts and a middle-slice thumbnail id, and the linked "
            "comparison study. Each read is audited."
        ),
        responses={200: STUDY_OVERVIEW_RESPONSE, 404: STUDY_NOT_FOUND_SWAGGER_RESPONSE},
    )
    def get(self, request, pk):
        study = getStudyQueryset().filter(pk=pk).first()
        if study is None:
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        data = StudyOverviewSerializer(getStudyOverviewData(study)).data
        # The study page polls this while images process: one audit row per user, study
        # and 5-minute window instead of one per poll. cache.add only succeeds once.
        if cache.add(f"audit:study-view:{request.user.pk}:{study.pk}", 1, 300):
            recordAudit(
                request,
                audit_actions.STUDY_VIEW,
                category=AuditCategory.READ,
                target=study,
            )
        return getSuccessResponse("Study details", data)


class StudyCompleteView(RisBaseAPIView):
    required_perms = {
        "POST": [CHANGE_STUDY],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Mark images complete",
        description=(
            "Needs at least 1 ready image, and every expected series of the "
            "procedure tagged with at least 1 ready image (else 409 "
            "`expected_series_missing` with `details.missing`: the labels); the "
            "order becomes `ready_for_read`. Already complete: 200 with no change. "
            "Optional `version` (the overview's `order_version`) guards against "
            "stale screens."
        ),
        request=StudyStatusChangeSerializer,
        add_validation_errors=True,
        responses={
            200: STUDY_OVERVIEW_RESPONSE,
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: OpenApiResponse(
                response=StudyCompleteErrorSerializer,
                description=(
                    "Order cancelled, report signed, stale `version`, or an expected "
                    "series missing"
                ),
                examples=[
                    *STATUS_CHANGE_409_RESPONSE.examples,
                    OpenApiExample(
                        "expected_series_missing",
                        value={
                            "msg": EXPECTED_SERIES_MISSING_MSG,
                            "code": "expected_series_missing",
                            "details": {"missing": ["AX SWAN", "AX T2"]},
                        },
                        response_only=True,
                    ),
                ],
            ),
            422: getSwaggerErrorsResponse(
                "No ready image yet (or a field error, `{msg, errors}`)",
                (NOTHING_TO_COMPLETE_MSG, "nothing_to_complete"),
            ),
        },
    )
    def post(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        serializer = StudyStatusChangeSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        with transaction.atomic():
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            error = getStatusChangeError(
                study, serializer.validated_data.get("version")
            )
            if error is not None:
                return error
            order = study.order
            if order.status == OrderStatusEnum.READY_FOR_READ.value:
                return getOverviewResponse("Images already complete", pk)
            if not hasReadyInstances(study):
                return getErrorResponse(
                    NOTHING_TO_COMPLETE_MSG,
                    "nothing_to_complete",
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            missing = getMissingExpectedLabels(study)
            if missing:
                return Response(
                    {
                        **getErrorBody(
                            EXPECTED_SERIES_MISSING_MSG, "expected_series_missing"
                        ),
                        "details": {"missing": missing},
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            change = setOrderStatus(order, OrderStatusEnum.READY_FOR_READ.value)
            study.completed_at = timezone.now()
            study.completed_by = request.user
            study.save(update_fields=["completed_at", "completed_by", "updated_at"])
            recordAudit(
                request,
                audit_actions.STUDY_COMPLETE,
                category=AuditCategory.WRITE,
                target=study,
                changes={"order_status": change},
            )
        return getOverviewResponse("Images marked complete", pk)


class StudyReopenView(RisBaseAPIView):
    required_perms = {
        "POST": [CHANGE_STUDY],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Reopen images",
        description=(
            "Moves a `ready_for_read` order back to `images_uploading` (until the "
            "report is signed). Not complete: 200 with no change. Optional `version`."
        ),
        request=StudyStatusChangeSerializer,
        add_validation_errors=True,
        responses={
            200: STUDY_OVERVIEW_RESPONSE,
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: STATUS_CHANGE_409_RESPONSE,
        },
    )
    def post(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        serializer = StudyStatusChangeSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        with transaction.atomic():
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            error = getStatusChangeError(
                study, serializer.validated_data.get("version")
            )
            if error is not None:
                return error
            if study.order.status != OrderStatusEnum.READY_FOR_READ.value:
                return getOverviewResponse("Images are not complete", pk)
            change = setOrderStatus(study.order, OrderStatusEnum.IMAGES_UPLOADING.value)
            markStudyIncomplete(study)
            recordAudit(
                request,
                audit_actions.STUDY_REOPEN,
                category=AuditCategory.WRITE,
                target=study,
                changes={"order_status": change},
            )
        return getOverviewResponse("Images reopened", pk)


class PriorStudiesView(RisBaseAPIView):
    required_perms = {
        "GET": [SET_COMPARISON_STUDY],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Prior studies of the same patient",
        description=(
            "Comparison candidates: the same patient's studies ordered before this "
            "one, not cancelled, with at least 1 ready image; newest first. The "
            "newest has `is_suggested: true`. Each read is audited."
        ),
        parameters=[getSwaggerQueryParamsSerializer()],
        responses={
            200: getSwaggerPaginatedResponseSerializer(PriorStudySerializer),
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        study = Study.objects.select_related("order").filter(pk=pk).first()
        if study is None:
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(findPriorStudies(study), request)
        suggested_id = page[0].pk if page and paginator.page.number == 1 else None
        rows = [
            {
                "id": prior.pk,
                "exam_date": getExamDate(prior.order),
                "accession_number": prior.order.accession_number,
                "ready_count": prior.ready_count,
                "is_suggested": prior.pk == suggested_id,
            }
            for prior in page
        ]
        recordAudit(
            request,
            audit_actions.STUDY_PRIORS_VIEW,
            category=AuditCategory.READ,
            target=study,
            changes={"results": paginator.page.paginator.count},
        )
        return paginator.get_paginated_response(
            PriorStudySerializer(rows, many=True).data
        )


class StudyComparisonView(RisBaseAPIView):
    required_perms = {
        "PUT": [SET_COMPARISON_STUDY],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Link, change or clear the comparison study",
        description=(
            "`comparison_study_id`: an earlier study of the same patient (not "
            "cancelled, at least 1 ready image), or null to clear. Audited with "
            "the old and new study ids only."
        ),
        request=ComparisonUpdateSerializer,
        add_validation_errors=True,
        responses={
            200: STUDY_OVERVIEW_RESPONSE,
            404: getSwaggerErrorsResponse(
                "No study, or no comparison study, with this id",
                (STUDY_NOT_FOUND_MSG, "not_found"),
                (COMPARISON_NOT_FOUND_MSG, "not_found"),
            ),
            409: getSwaggerErrorResponse(
                "The report is signed",
                WRITE_ERROR_MSGS["series_locked"],
                "series_locked",
            ),
            422: getSwaggerErrorsResponse(
                "Not a valid prior (or a field error, `{msg, errors}`)",
                (COMPARISON_PATIENT_MISMATCH_MSG, "comparison_patient_mismatch"),
                (COMPARISON_NOT_PRIOR_MSG, "comparison_not_prior"),
            ),
        },
    )
    def put(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        serializer = ComparisonUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        new_id = serializer.validated_data["comparison_study_id"]

        with transaction.atomic():
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            if study.locked_at is not None:
                return getWriteErrorResponse("series_locked")
            if new_id is not None:
                prior = Study.objects.select_related("order").filter(pk=new_id).first()
                if prior is None:
                    return getNotFoundResponse(COMPARISON_NOT_FOUND_MSG)
                if prior.order.patient_id != study.order.patient_id:
                    return getErrorResponse(
                        COMPARISON_PATIENT_MISMATCH_MSG,
                        "comparison_patient_mismatch",
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                    )
                if not findPriorStudies(study).filter(pk=prior.pk).exists():
                    return getErrorResponse(
                        COMPARISON_NOT_PRIOR_MSG,
                        "comparison_not_prior",
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                    )
            old_id = study.comparison_study_id
            if old_id != new_id:
                study.comparison_study_id = new_id
                study.save(update_fields=["comparison_study", "updated_at"])
                recordAudit(
                    request,
                    audit_actions.STUDY_COMPARISON_SET,
                    category=AuditCategory.WRITE,
                    target=study,
                    changes={
                        "comparison_study_id": [
                            str(old_id) if old_id else None,
                            str(new_id) if new_id else None,
                        ]
                    },
                )
        return getOverviewResponse("Comparison study saved", pk)


class SeriesTagView(RisBaseAPIView):
    required_perms = {
        "PATCH": [CHANGE_STUDY],
    }

    @extendSchema(
        tags=STUDIES_SWAGGER_TAGS,
        summary="Tag a series as an expected series",
        description=(
            "`slot`: one of the order's procedure's expected series "
            "(`expected_series[].slot` of the overview), or null to remove the tag. "
            "Returns the study overview. Audited with the old and new slot."
        ),
        request=SeriesTagSerializer,
        add_validation_errors=True,
        responses={
            200: STUDY_OVERVIEW_RESPONSE,
            404: getSwaggerErrorResponse(
                "No series with this id", SERIES_NOT_FOUND_MSG, "not_found"
            ),
            409: getSwaggerErrorsResponse(
                "Order cancelled, report signed, or the tag is on another series",
                (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
                (WRITE_ERROR_MSGS["series_locked"], "series_locked"),
                (SLOT_TAKEN_MSG, "slot_taken"),
            ),
        },
    )
    def patch(self, request, pk):
        study_id = (
            Series.objects.filter(pk=pk).values_list("study_id", flat=True).first()
        )
        if study_id is None:
            return getNotFoundResponse(SERIES_NOT_FOUND_MSG)
        serializer = SeriesTagSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        slot = serializer.validated_data["slot"]

        with transaction.atomic():
            study = lockStudy(study_id)  # serialises tag changes of one study
            blocked = getStudyWriteError(study, study.order)
            if blocked is not None:
                return blocked
            expected = [key for key, _ in PROCEDURE_SERIES[study.order.procedure]]
            if slot is not None and slot not in expected:
                return getValidationErrorResponse({"slot": [SLOT_NOT_EXPECTED_MSG]})
            if (
                slot is not None
                and Series.objects.filter(study=study, slot=slot)
                .exclude(pk=pk)
                .exists()
            ):
                return getErrorResponse(
                    SLOT_TAKEN_MSG, "slot_taken", status.HTTP_409_CONFLICT
                )
            series = Series.objects.get(pk=pk)
            if series.slot != slot:
                old_slot = series.slot
                series.slot = slot
                series.save(update_fields=["slot", "updated_at"])
                recordAudit(
                    request,
                    audit_actions.SERIES_TAG,
                    category=AuditCategory.WRITE,
                    target=series,
                    changes={"slot": [old_slot, slot]},
                )
        return getOverviewResponse("Series tag saved", study_id)
