"""Import by accession and the Mismatch worklist (Sectra/RIS model): the RIS owns the
orders; whole studies are imported and matched to an order by the DICOM
AccessionNumber; what doesn't match waits here until staff attach or discard it."""

from django.conf import settings
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Count
from drf_spectacular.utils import OpenApiResponse
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_imaging.enums import UNMATCHED_REASON_LABELS
from app_imaging.models import UnmatchedStudy
from app_imaging.utils import (
    DUPLICATE,
    WRITE_ERROR_MSGS,
    createStudyForOrder,
    deleteStoredFiles,
    getOrCreateSeries,
    getSopInstance,
    getStudyWriteError,
    getWriteErrorResponse,
    hasDicomMagic,
    importInstance,
    isSamePatient,
    readImportHeader,
    readSeriesHeader,
    storeUploadedInstance,
)
from app_imaging.v1_api.serializers import (
    ImportResultSerializer,
    InstanceUploadSerializer,
    UnmatchedAttachResultSerializer,
    UnmatchedAttachSerializer,
    UnmatchedListItemSerializer,
    UnmatchedListQuerySerializer,
)
from app_imaging.v1_api.views.instances_views import (
    INVALID_DICOM_MSG,
    getFileTooLargeMsg,
)
from app_ris.models import Order
from app_ris.utils import RisBaseAPIView
from services.imaging_services import processInstance
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.search_utils import applySearch
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

IMPORT_SWAGGER_TAGS = ["imaging - import"]
UNMATCHED_NOT_FOUND_MSG = "Unmatched study not found"
UNMATCHED_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No unmatched study with this id", UNMATCHED_NOT_FOUND_MSG, "not_found"
)
PATIENT_MISMATCH_MSG = "The images belong to another patient (MRN differs)."
ORDER_NOT_FOUND_MSG = "Order not found."

IMPORT_RESULT_SWAGGER_RESPONSE = getSwaggerSuccessResponseSerializer(
    ImportResultSerializer
)

IMPORT_IMAGES = "app_imaging.import_images"
VIEW_UNMATCHED = "app_imaging.view_unmatchedstudy"
ATTACH_UNMATCHED = "app_imaging.attach_unmatchedstudy"
DELETE_UNMATCHED = "app_imaging.delete_unmatchedstudy"


class ImportView(RisBaseAPIView):
    required_perms = {
        "POST": [IMPORT_IMAGES],
    }
    parser_classes = [MultiPartParser]

    @extendSchema(
        tags=IMPORT_SWAGGER_TAGS,
        summary="Import one DICOM file (matched by accession)",
        description=(
            "Multipart `file`: one DICOM Part 10 file, the only way images come in "
            "(checked for size, `DICM` at byte 128 and a readable SeriesInstanceUID; "
            "else 422 `invalid_dicom`). The header's AccessionNumber finds the "
            "order. Same patient (PatientID = MRN) and a writable order: the file "
            "joins the order's study (`result: matched`) in the series of its "
            "SeriesInstanceUID; a new series whose SeriesDescription matches an "
            "untagged expected series of the procedure is tagged to it. Processing "
            "runs in the background and rewrites the stored header to the order; "
            "the first file moves the order to `images_uploading`. Otherwise it "
            "goes to the Mismatch worklist "
            "(`result: unmatched`, `reason`: `no_order`, `patient_mismatch` or "
            "`order_closed`), grouped by StudyInstanceUID + AccessionNumber. Both "
            "return 202. Idempotent per SOPInstanceUID: a file already in the "
            "matched study (not rejected; a rejected one is replaced), or already "
            "in the same Mismatch row, stores nothing and returns 200 "
            "`result: duplicate` with `instance_id`, `study_id` and `accession`, or "
            "with `unmatched_id`. Audited."
        ),
        request={"multipart/form-data": InstanceUploadSerializer},
        add_validation_errors=True,
        responses={
            200: IMPORT_RESULT_SWAGGER_RESPONSE,
            202: IMPORT_RESULT_SWAGGER_RESPONSE,
            413: getSwaggerErrorResponse(
                "Over DICOM_MAX_FILE_MB", "File is larger than 50 MB.", "file_too_large"
            ),
            422: getSwaggerErrorsResponse(
                "Not a DICOM Part 10 file (or a field error, `{msg, errors}`)",
                (INVALID_DICOM_MSG, "invalid_dicom"),
            ),
        },
    )
    def post(self, request):
        serializer = InstanceUploadSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        upload = serializer.validated_data["file"]  # its name is never stored or logged
        if upload.size > settings.DICOM_MAX_FILE_MB * 1024 * 1024:
            return getErrorResponse(
                getFileTooLargeMsg(),
                "file_too_large",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        header = readImportHeader(upload) if hasDicomMagic(upload) else None
        if header is None:
            return getErrorResponse(
                INVALID_DICOM_MSG,
                "invalid_dicom",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        response_status = status.HTTP_202_ACCEPTED
        with transaction.atomic():
            outcome = importInstance(upload, header, request.user)
            if outcome["result"] == DUPLICATE:
                response_status = status.HTTP_200_OK
                msg = "Already imported"
                if "instance" in outcome:
                    instance = outcome["instance"]
                    action, target = audit_actions.INSTANCE_UPLOAD, instance
                    data = {
                        "result": DUPLICATE,
                        "instance_id": instance.pk,
                        "study_id": outcome["study"].pk,
                        "accession": header["accession_number"],
                    }
                else:
                    action, target = (
                        audit_actions.UNMATCHED_RECEIVE,
                        outcome["unmatched"],
                    )
                    data = {"result": DUPLICATE, "unmatched_id": target.pk}
                # nothing stored: the attempt is recorded against the existing row
                recordAudit(
                    request,
                    action,
                    category=AuditCategory.WRITE,
                    target=target,
                    changes={"via": "import", "result": DUPLICATE},
                )
            elif outcome["result"] == "matched":
                instance = outcome["instance"]
                changes = {"via": "import"}
                if outcome["status_change"]:
                    changes["order_status"] = outcome["status_change"]
                recordAudit(
                    request,
                    audit_actions.INSTANCE_UPLOAD,
                    category=AuditCategory.WRITE,
                    target=instance,
                    changes=changes,
                )
                instance_id = str(instance.pk)
                transaction.on_commit(lambda: processInstance.delay(instance_id))
                data = {
                    "result": "matched",
                    "instance_id": instance.pk,
                    "series_id": outcome["series"].pk,
                    "study_id": outcome["study"].pk,
                    "accession": header["accession_number"],
                }
                msg = "Matched to the order"
            else:
                recordAudit(
                    request,
                    audit_actions.UNMATCHED_RECEIVE,
                    category=AuditCategory.WRITE,
                    target=outcome["unmatched"],
                    changes={"reason": outcome["reason"]},
                )
                data = {
                    "result": "unmatched",
                    "unmatched_id": outcome["unmatched"].pk,
                    "reason": outcome["reason"],
                }
                msg = "Sent to the Mismatch worklist"
        return getSuccessResponse(msg, data, response_status)


class UnmatchedPagination(CustomPageNumberPagination):
    page_size = 25
    max_page_size = 100


class UnmatchedListView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_UNMATCHED],
    }

    @extendSchema(
        operation_id="imaging_v1_admin_unmatched_list",
        tags=IMPORT_SWAGGER_TAGS,
        summary="Mismatch worklist",
        description=(
            "Imported studies that matched no writable order, newest first, with the "
            "header values as read (PHI). `q` (2-80 characters): every word must "
            "appear (contains, case-insensitive) in the name, MRN, accession, Study "
            "Instance UID, reason (No order / Patient mismatch / Order closed) or "
            "received date (any common date format, day first). 25 per page, "
            "`page_size` up to 100. Send `q` from the app only; it's never logged."
        ),
        parameters=[UnmatchedListQuerySerializer],
        add_validation_errors=True,
        responses={
            200: getSwaggerPaginatedResponseSerializer(UnmatchedListItemSerializer)
        },
    )
    def get(self, request):
        query = UnmatchedListQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        q = query.validated_data.get("q")

        items = UnmatchedStudy.objects.annotate(instance_count=Count("instances"))
        if q:
            items = applySearch(
                items,
                q,
                text_fields=(
                    "patient_name",
                    "patient_id",
                    "accession_number",
                    "study_instance_uid",
                ),
                date_fields=("received_at__date",),
                choice_fields=(("reason", UNMATCHED_REASON_LABELS),),
            )
        items = items.order_by("-received_at", "id")

        paginator = UnmatchedPagination()
        page = paginator.paginate_queryset(items, request)
        # PHI list read: record that a search happened, never the search text
        recordAudit(
            request,
            audit_actions.UNMATCHED_VIEW,
            category=AuditCategory.READ,
            changes={"has_query": bool(q), "results": len(page or [])},
        )
        return paginator.get_paginated_response(
            UnmatchedListItemSerializer(page, many=True).data
        )


class UnmatchedAttachView(RisBaseAPIView):
    required_perms = {
        "POST": [ATTACH_UNMATCHED],
    }

    @extendSchema(
        tags=IMPORT_SWAGGER_TAGS,
        summary="Attach an unmatched study to an order",
        description=(
            "Moves every file of the row into the order's study through the normal "
            "pipeline (series grouping, then the header rewrite to the order's "
            "patient, MRN and accession), then deletes the row and its files under "
            "`unmatched/`. A file whose SOPInstanceUID is already in the study is "
            "skipped (not counted in `instance_count`). The order's patient MRN must equal the header PatientID "
            "(else 409 `patient_mismatch`); the order must be writable (409 "
            "`order_cancelled` / `series_locked`). An unknown order is a 422 on "
            "`order_id`."
        ),
        request=UnmatchedAttachSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(UnmatchedAttachResultSerializer),
            404: UNMATCHED_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "Another patient's images, or the order can't take images",
                (PATIENT_MISMATCH_MSG, "patient_mismatch"),
                (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
                (WRITE_ERROR_MSGS["series_locked"], "series_locked"),
            ),
        },
    )
    def post(self, request, pk):
        if not UnmatchedStudy.objects.filter(pk=pk).exists():
            return getNotFoundResponse(UNMATCHED_NOT_FOUND_MSG)
        serializer = UnmatchedAttachSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        order = (
            Order.objects.select_related("patient")
            .filter(
                pk=serializer.validated_data["order_id"],
                patient__deleted_at__isnull=True,
            )
            .first()
        )
        if order is None:
            return getValidationErrorResponse({"order_id": [ORDER_NOT_FOUND_MSG]})

        new_ids: list[str] = []
        copied_keys: list[str] = []
        with transaction.atomic():
            unmatched = UnmatchedStudy.objects.select_for_update().filter(pk=pk).first()
            if unmatched is None:  # attached or discarded by someone else meanwhile
                return getNotFoundResponse(UNMATCHED_NOT_FOUND_MSG)
            if not isSamePatient(unmatched.patient_id, order.patient.mrn):
                recordAudit(
                    request,
                    audit_actions.UNMATCHED_ATTACH,
                    category=AuditCategory.WRITE,
                    status=AuditStatus.FAILED,
                    target=unmatched,
                    changes={"reason": "patient_mismatch"},
                )
                return getErrorResponse(
                    PATIENT_MISMATCH_MSG, "patient_mismatch", status.HTTP_409_CONFLICT
                )
            study = createStudyForOrder(order)
            blocked = getStudyWriteError(study, order)
            if blocked is not None:
                return blocked

            items = list(unmatched.instances.order_by("created_at", "id"))
            status_change = None
            # shortcut: copies every file in this request under the study lock; move
            # to a Celery task if Mismatch studies grow past a few hundred files
            try:
                for item in items:
                    sop_uid = item.sop_instance_uid
                    if sop_uid and getSopInstance(study, sop_uid) is not None:
                        continue  # already in the study: skipped, no new series
                    with default_storage.open(item.file_key, "rb") as stored:
                        header = readSeriesHeader(stored)
                        if header is None:  # read fine at import; never expected
                            continue
                        instance, change, error_code = storeUploadedInstance(
                            getOrCreateSeries(study, header),
                            stored,
                            item.uploaded_by,
                            item.sop_instance_uid,
                        )
                    if error_code == DUPLICATE:  # already in the study: skipped
                        continue
                    if error_code is not None:  # closed meanwhile
                        transaction.set_rollback(True)
                        deleteStoredFiles(copied_keys)
                        return getWriteErrorResponse(error_code)
                    copied_keys.append(instance.dicom_key)
                    new_ids.append(str(instance.pk))
                    status_change = status_change or change
            except Exception:
                deleteStoredFiles(copied_keys)
                raise

            changes = {"order": str(order.pk), "instance_count": len(new_ids)}
            if status_change:
                changes["order_status"] = status_change
            recordAudit(
                request,
                audit_actions.UNMATCHED_ATTACH,
                category=AuditCategory.WRITE,
                target=unmatched,
                changes=changes,
            )
            unmatched_keys = [item.file_key for item in items]
            unmatched.delete()
            transaction.on_commit(lambda: deleteStoredFiles(unmatched_keys))
            for instance_id in new_ids:
                transaction.on_commit(
                    lambda instance_id=instance_id: processInstance.delay(instance_id)
                )
        return getSuccessResponse(
            "Attached to the order",
            {
                "order_id": order.pk,
                "study_id": study.pk,
                "instance_count": len(new_ids),
            },
        )


class UnmatchedDetailView(RisBaseAPIView):
    required_perms = {
        "DELETE": [DELETE_UNMATCHED],
    }

    @extendSchema(
        tags=IMPORT_SWAGGER_TAGS,
        summary="Discard an unmatched study",
        description="Deletes the row and its stored files (after commit). Audited.",
        responses={
            204: OpenApiResponse(description="Discarded"),
            404: UNMATCHED_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def delete(self, request, pk):
        with transaction.atomic():
            unmatched = UnmatchedStudy.objects.select_for_update().filter(pk=pk).first()
            if unmatched is None:
                return getNotFoundResponse(UNMATCHED_NOT_FOUND_MSG)
            keys = list(unmatched.instances.values_list("file_key", flat=True))
            recordAudit(
                request,
                audit_actions.UNMATCHED_DISCARD,
                category=AuditCategory.WRITE,
                target=unmatched,
                changes={"reason": unmatched.reason, "instance_count": len(keys)},
            )
            unmatched.delete()
            transaction.on_commit(lambda: deleteStoredFiles(keys))
        return Response(status=status.HTTP_204_NO_CONTENT)
