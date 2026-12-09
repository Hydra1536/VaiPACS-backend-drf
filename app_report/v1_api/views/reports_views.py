from django.db import transaction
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
from app_imaging.models import Study
from app_imaging.utils import (
    WRITE_ERROR_MSGS,
    getWriteErrorResponse,
    lockStudy,
)
from app_report.enums import ReportStatusEnum
from app_report.models import Report, ReportTemplate
from app_report.utils import (
    NOT_AUTHOR_MSG,
    SIGN_REQUIRED_KEYS,
    addReportAddendum,
    assertAuthor,
    getDefaultTemplate,
    getReportQueryset,
    mergeSections,
    sectionsFromTemplate,
    signReport,
)
from app_report.v1_api.serializers import (
    ReportAddendumCreateSerializer,
    ReportSaveSerializer,
    ReportSerializer,
    ReportSignSerializer,
    ReportTemplateListQuerySerializer,
    ReportTemplateSerializer,
)
from app_ris.enums import OrderStatusEnum
from app_ris.utils import RisBaseAPIView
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

TEMPLATES_SWAGGER_TAGS = ["reports - templates"]
REPORTS_SWAGGER_TAGS = ["reports - reports"]
STUDY_NOT_FOUND_MSG = "Study not found"
REPORT_NOT_FOUND_MSG = "Report not found"
EDIT_CONFLICT_MSG = "Someone else changed this. Reload and try again."
REPORT_SIGNED_MSG = "Signed reports can't be edited. Add an addendum."
REPORT_NOT_SIGNED_MSG = "Sign the report before adding an addendum."
TEMPLATE_NOT_FOUND_MSG = "That report template isn't available."
IMAGES_NOT_COMPLETE_MSG = "Mark the images complete before signing."
SECTION_REQUIRED_MSG = "Write this section before signing."

STUDY_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No study with this id", STUDY_NOT_FOUND_MSG, "not_found"
)
REPORT_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No report with this id", REPORT_NOT_FOUND_MSG, "not_found"
)
NOT_AUTHOR_SWAGGER_RESPONSE = getSwaggerErrorsResponse(
    "Missing permission, or not the draft's author",
    ("You do not have permission to perform this action.", "permission_denied"),
    (NOT_AUTHOR_MSG, "not_author"),
)
REPORT_RESPONSE = getSwaggerSuccessResponseSerializer(ReportSerializer)

VIEW_REPORT_TEMPLATE = "app_report.view_reporttemplate"
VIEW_REPORT = "app_report.view_report"
CHANGE_REPORT = "app_report.change_report"
SIGN_REPORT = "app_report.sign_report"
ADD_REPORT_ADDENDUM = "app_report.add_reportaddendum"


def getReportData(report_id):
    return ReportSerializer(getReportQueryset().get(pk=report_id)).data


def getConflictResponse(msg, code):
    return getErrorResponse(msg, code, status.HTTP_409_CONFLICT)


class ReportTemplateListView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_REPORT_TEMPLATE],
    }

    @extendSchema(
        tags=TEMPLATES_SWAGGER_TAGS,
        summary="Active report templates",
        description=(
            "Active templates only, by name; `procedure` filters to one procedure "
            "(the order's `procedure`). Each template lists its sections in order "
            "with their default text."
        ),
        parameters=[ReportTemplateListQuerySerializer],
        add_validation_errors=True,
        responses={
            200: getSwaggerPaginatedResponseSerializer(ReportTemplateSerializer)
        },
    )
    def get(self, request):
        query = ReportTemplateListQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        templates = ReportTemplate.objects.filter(is_active=True).order_by("name", "id")
        procedure = query.validated_data.get("procedure")
        if procedure:
            templates = templates.filter(procedure=procedure)
        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(templates, request)
        return paginator.get_paginated_response(
            ReportTemplateSerializer(page, many=True).data
        )


class StudyReportView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_REPORT],
        "PUT": [CHANGE_REPORT],
    }

    @extendSchema(
        tags=REPORTS_SWAGGER_TAGS,
        summary="The study's report",
        description=(
            "The report with its sections, status, template, author, signer and "
            "addenda; `data: null` when no draft exists yet (nothing is created). "
            "Each read of a report is audited."
        ),
        responses={
            200: getSwaggerSuccessResponseSerializer(ReportSerializer, nullable=True),
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        report = getReportQueryset().filter(study_id=pk).first()
        if report is None:
            if not Study.objects.filter(pk=pk).exists():
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            return getSuccessResponse("No report yet", None)
        data = ReportSerializer(report).data
        recordAudit(
            request,
            audit_actions.REPORT_VIEW,
            category=AuditCategory.READ,
            target=report,
        )
        return getSuccessResponse("Report", data)

    @extendSchema(
        tags=REPORTS_SWAGGER_TAGS,
        summary="Save the draft (autosave)",
        description=(
            "The first save creates the draft from `template_id`, else from the "
            "single active template for the order's procedure, else with Findings + "
            "Impression only; the caller becomes the author. Later saves: author "
            "only, current `version`, and exactly the stored section keys (any "
            "order). Each `text` is at most 20,000 characters (blank is fine). "
            "Audited with the section lengths only, never the text."
        ),
        request=ReportSaveSerializer,
        add_validation_errors=True,
        responses={
            200: REPORT_RESPONSE,
            403: NOT_AUTHOR_SWAGGER_RESPONSE,
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "Report signed, stale or missing `version`, or order cancelled",
                (REPORT_SIGNED_MSG, "report_signed"),
                (EDIT_CONFLICT_MSG, "edit_conflict"),
                (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
            ),
            422: getSwaggerErrorsResponse(
                "Unknown or inactive template (or a field error, `{msg, errors}`)",
                (TEMPLATE_NOT_FOUND_MSG, "template_not_found"),
            ),
        },
    )
    def put(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        serializer = ReportSaveSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data

        with transaction.atomic():
            # the study row lock serialises every write to its report
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            if study.order.status == OrderStatusEnum.CANCELLED.value:
                return getWriteErrorResponse("order_cancelled")
            report = Report.objects.filter(study=study).first()
            template = None
            if report is None:
                old_version = None
                if data.get("template_id") is not None:
                    template = ReportTemplate.objects.filter(
                        pk=data["template_id"],
                        is_active=True,
                        procedure=study.order.procedure,
                    ).first()
                    if template is None:
                        return getErrorResponse(
                            TEMPLATE_NOT_FOUND_MSG,
                            "template_not_found",
                            status.HTTP_422_UNPROCESSABLE_ENTITY,
                        )
                else:
                    template = getDefaultTemplate(study.order.procedure)
                stored = sectionsFromTemplate(template)
            else:
                if report.status != ReportStatusEnum.DRAFT.value:
                    return getConflictResponse(REPORT_SIGNED_MSG, "report_signed")
                assertAuthor(report, request.user)
                if data.get("version") != report.version:
                    return getConflictResponse(EDIT_CONFLICT_MSG, "edit_conflict")
                old_version = report.version
                stored = report.sections

            sections = mergeSections(stored, data["sections"])
            if sections is None:
                keys = ", ".join(item["key"] for item in stored)
                return getValidationErrorResponse(
                    {"sections": [f"Send exactly these sections: {keys}."]}
                )
            if report is None:
                report = Report.objects.create(
                    study=study,
                    template=template,
                    sections=sections,
                    author=request.user,
                )
            else:
                report.sections = sections
                report.version += 1
                report.save(update_fields=["sections", "version", "updated_at"])
            # lengths only: the text is PHI
            recordAudit(
                request,
                audit_actions.REPORT_SAVE,
                category=AuditCategory.WRITE,
                target=report,
                changes={
                    "version": [old_version, report.version],
                    "section_lengths": {
                        item["key"]: len(item["text"]) for item in sections
                    },
                },
            )
            if old_version is None and template is not None:
                recordAudit(
                    request,
                    audit_actions.REPORT_CREATE_FROM_TEMPLATE,
                    category=AuditCategory.WRITE,
                    target=report,
                    changes={"template_id": str(template.pk)},
                )
        return getSuccessResponse("Report saved", getReportData(report.pk))


class ReportSignView(RisBaseAPIView):
    required_perms = {
        "POST": [SIGN_REPORT],
    }

    @extendSchema(
        tags=REPORTS_SWAGGER_TAGS,
        summary="Sign the report",
        description=(
            "Author only, current `version`, images marked complete (order "
            "`ready_for_read`), and Findings and Impression not blank (else 422 "
            "`{msg, errors}` keyed by section). In one step: the report becomes "
            "`signed`, the order `reported`, and the study's images and comparison "
            "link lock (`series_locked`). Signed reports can't be edited."
        ),
        request=ReportSignSerializer,
        add_validation_errors=True,
        responses={
            200: REPORT_RESPONSE,
            403: NOT_AUTHOR_SWAGGER_RESPONSE,
            404: REPORT_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "Already signed, stale `version`, or images not complete",
                (REPORT_SIGNED_MSG, "report_signed"),
                (EDIT_CONFLICT_MSG, "edit_conflict"),
                (IMAGES_NOT_COMPLETE_MSG, "images_not_complete"),
            ),
        },
    )
    def post(self, request, pk):
        report = Report.objects.filter(pk=pk).first()
        if report is None:
            return getNotFoundResponse(REPORT_NOT_FOUND_MSG)
        serializer = ReportSignSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)

        with transaction.atomic():
            study = lockStudy(report.study_id)
            report.refresh_from_db()
            if report.status != ReportStatusEnum.DRAFT.value:
                return getConflictResponse(REPORT_SIGNED_MSG, "report_signed")
            assertAuthor(report, request.user)
            if serializer.validated_data["version"] != report.version:
                return getConflictResponse(EDIT_CONFLICT_MSG, "edit_conflict")
            order = study.order
            if order.status != OrderStatusEnum.READY_FOR_READ.value:
                return getConflictResponse(
                    IMAGES_NOT_COMPLETE_MSG, "images_not_complete"
                )
            texts = {item["key"]: item["text"] for item in report.sections}
            blank = [
                key for key in SIGN_REQUIRED_KEYS if not texts.get(key, "").strip()
            ]
            if blank:
                return getValidationErrorResponse(
                    {key: [SECTION_REQUIRED_MSG] for key in blank}
                )
            old_version, change = signReport(report, study, request.user)
            recordAudit(
                request,
                audit_actions.REPORT_SIGN,
                category=AuditCategory.WRITE,
                target=report,
                changes={
                    "version": [old_version, report.version],
                    "order_status": change,
                },
            )
        return getSuccessResponse("Report signed", getReportData(report.pk))


class ReportAddendumCreateView(RisBaseAPIView):
    required_perms = {
        "POST": [ADD_REPORT_ADDENDUM],
    }

    @extendSchema(
        tags=REPORTS_SWAGGER_TAGS,
        summary="Add an addendum",
        description=(
            "Signed or amended reports only. The addendum (1-5,000 characters) is "
            "signed by the caller when saved and can't be edited; the report "
            "becomes `amended` and its `version` goes up. Audited with the length "
            "only, never the text."
        ),
        request=ReportAddendumCreateSerializer,
        add_validation_errors=True,
        responses={
            201: REPORT_RESPONSE,
            404: REPORT_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorResponse(
                "The report is still a draft",
                REPORT_NOT_SIGNED_MSG,
                "report_not_signed",
            ),
        },
    )
    def post(self, request, pk):
        report = Report.objects.filter(pk=pk).first()
        if report is None:
            return getNotFoundResponse(REPORT_NOT_FOUND_MSG)
        serializer = ReportAddendumCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        text = serializer.validated_data["text"]

        with transaction.atomic():
            lockStudy(report.study_id)
            report.refresh_from_db()
            if report.status == ReportStatusEnum.DRAFT.value:
                return getConflictResponse(REPORT_NOT_SIGNED_MSG, "report_not_signed")
            addendum, old_version = addReportAddendum(report, text, request.user)
            # length only: the text is PHI
            recordAudit(
                request,
                audit_actions.REPORT_ADDEND,
                category=AuditCategory.WRITE,
                target=report,
                changes={
                    "addendum_id": str(addendum.pk),
                    "text_length": len(text),
                    "version": [old_version, report.version],
                },
            )
        return getSuccessResponse(
            "Addendum added", getReportData(report.pk), status.HTTP_201_CREATED
        )
