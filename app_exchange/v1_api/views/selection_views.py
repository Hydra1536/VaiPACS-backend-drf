from collections import defaultdict

from django.db import transaction
from rest_framework import status

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_exchange.models import (
    ExportClinicalInfo,
    ExportSelection,
    ExportSelectionItem,
)
from app_exchange.utils import (
    getSelectionData,
    getSendableInstances,
)
from app_exchange.v1_api.serializers import (
    ExportSelectionSerializer,
    ExportSelectionUpdateSerializer,
)
from app_imaging.enums import BurnedInEnum, InstanceStatusEnum
from app_imaging.models import Instance, Series, Study
from app_imaging.utils import (
    WRITE_ERROR_MSGS,
    getStudyQueryset,
    getWriteErrorResponse,
    lockStudy,
)
from app_ris.enums import OrderStatusEnum
from app_ris.utils import RisBaseAPIView
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.swagger_utils import getSwaggerSuccessResponseSerializer

SELECTION_SWAGGER_TAGS = ["exchange - export selection"]
STUDY_NOT_FOUND_MSG = "Study not found"
COMPARISON_NOT_LINKED_MSG = "Link a comparison study first."
BURNED_IN_MSG = "This image may contain burned-in patient details and can't be sent."
DUPLICATE_MSG = "Each series and each image can be selected only once."
SERIES_NOT_IN_STUDY_MSG = "Series {} is not a series of this study."
NOT_SELECTABLE_MSG = "Image {} is not a ready image of series {}."

SELECTION_RESPONSE = getSwaggerSuccessResponseSerializer(ExportSelectionSerializer)
STUDY_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No study with this id", STUDY_NOT_FOUND_MSG, "not_found"
)
SELECTION_FIELDS = ("items", "comparison_items")

VIEW_EXPORT_SELECTION = "app_exchange.view_exportselection"
CHANGE_EXPORT_SELECTION = "app_exchange.change_exportselection"


def getSelectionResponse(msg, study_id):
    return getSuccessResponse(
        msg,
        ExportSelectionSerializer(
            getSelectionData(getStudyQueryset().get(pk=study_id))
        ).data,
    )


def getSelectionPicks(study, data):
    """
    (error response, None) for the first problem with the PUT's series and images,
    else (None, {field: [instance ids]}). A whole series (all: true) becomes its
    sendable images now; the study is locked, so the set can't change underneath.
    A group with no images and all: false selects nothing and is ignored.
    """
    part_study_ids = {
        "items": study.pk,
        "comparison_items": study.comparison_study_id,
    }
    data = {
        field: [group for group in data[field] if group["all"] or group["instance_ids"]]
        for field in SELECTION_FIELDS
    }
    if study.comparison_study_id is None and data["comparison_items"]:
        return getErrorResponse(
            COMPARISON_NOT_LINKED_MSG,
            "comparison_not_linked",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        ), None
    series_ids = [
        group["series_id"] for field in SELECTION_FIELDS for group in data[field]
    ]
    if len(series_ids) != len(set(series_ids)):
        return getValidationErrorResponse({"items": [DUPLICATE_MSG]}), None
    series_study_ids = dict(
        Series.objects.filter(pk__in=series_ids).values_list("id", "study_id")
    )
    for field in SELECTION_FIELDS:
        for group in data[field]:
            if series_study_ids.get(group["series_id"]) != part_study_ids[field]:
                return getValidationErrorResponse(
                    {field: [SERIES_NOT_IN_STUDY_MSG.format(group["series_id"])]}
                ), None

    whole: dict = defaultdict(list)
    for series_id, instance_id in getSendableInstances(
        series_id__in=[
            group["series_id"]
            for field in SELECTION_FIELDS
            for group in data[field]
            if group["all"]
        ]
    ).values_list("series_id", "id"):
        whole[series_id].append(instance_id)
    picks = {
        field: [
            instance_id
            for group in data[field]
            for instance_id in (
                whole[group["series_id"]] if group["all"] else group["instance_ids"]
            )
        ]
        for field in SELECTION_FIELDS
    }
    ids = picks["items"] + picks["comparison_items"]
    if len(ids) != len(set(ids)):
        return getValidationErrorResponse({"items": [DUPLICATE_MSG]}), None

    instances = Instance.objects.in_bulk(
        [
            i
            for field in SELECTION_FIELDS
            for g in data[field]
            for i in g["instance_ids"]
        ]
    )
    for field in SELECTION_FIELDS:
        for group in data[field]:
            for instance_id in group["instance_ids"]:
                instance = instances.get(instance_id)
                if (
                    instance is None
                    or instance.series_id != group["series_id"]
                    or instance.deleted_at is not None
                    or instance.status != InstanceStatusEnum.READY.value
                ):
                    message = NOT_SELECTABLE_MSG.format(instance_id, group["series_id"])
                    return getValidationErrorResponse({field: [message]}), None
    if any(item.burned_in == BurnedInEnum.YES.value for item in instances.values()):
        return getErrorResponse(
            BURNED_IN_MSG, "burned_in_image", status.HTTP_422_UNPROCESSABLE_ENTITY
        ), None
    return None, picks


class ExportSelectionView(RisBaseAPIView):
    required_perms = {
        "GET": [VIEW_EXPORT_SELECTION],
        "PUT": [CHANGE_EXPORT_SELECTION],
    }

    @extendSchema(
        tags=SELECTION_SWAGGER_TAGS,
        summary="Export selection",
        description=(
            "The images picked to go out with the result: one row per series of the "
            "current study and of the currently linked comparison study, with its "
            "tag, ready count and picked image ids. Before the first save, every "
            "sendable image of each tagged expected series is picked. "
            "Also the clinical information (pre-filled from the order until the "
            "first save); the patient's age band and sex (never the date of birth). "
            "Picks of an older comparison link and deleted images are left out. "
            "Each read is audited."
        ),
        responses={200: SELECTION_RESPONSE, 404: STUDY_NOT_FOUND_SWAGGER_RESPONSE},
    )
    def get(self, request, pk):
        study = getStudyQueryset().filter(pk=pk).first()
        if study is None:
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        data = ExportSelectionSerializer(getSelectionData(study)).data
        recordAudit(
            request,
            audit_actions.EXPORT_SELECTION_VIEW,
            category=AuditCategory.READ,
            target=study,
        )
        return getSuccessResponse("Export selection", data)

    @extendSchema(
        tags=SELECTION_SWAGGER_TAGS,
        summary="Replace the export selection",
        description=(
            "Whole-set replace, by series id. `items`: this study's series, "
            "`comparison_items`: the linked comparison study's series (needs a "
            "link). Each entry is `{series_id, all: true}` (every ready image of "
            "the series that isn't flagged burned-in) or `{series_id, "
            "instance_ids}` (ready images of that series). Any series may be sent "
            "or left out (one, several or all); no image cap; no duplicate series "
            "or image; no burned-in image. "
            "A cancelled order is 409 `order_cancelled`. `clinical_info` "
            "(optional) is saved with it; the order's indication never changes. "
            "Picks of an older comparison link are dropped. Audited with counts and "
            "a `clinical_info_changed` flag only, never the text."
        ),
        request=ExportSelectionUpdateSerializer,
        add_validation_errors=True,
        responses={
            200: SELECTION_RESPONSE,
            404: STUDY_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorsResponse(
                "The order was cancelled",
                (WRITE_ERROR_MSGS["order_cancelled"], "order_cancelled"),
            ),
            422: getSwaggerErrorsResponse(
                "No comparison link or a burned-in image (or a field error, "
                "`{msg, errors}`)",
                (COMPARISON_NOT_LINKED_MSG, "comparison_not_linked"),
                (BURNED_IN_MSG, "burned_in_image"),
            ),
        },
    )
    def put(self, request, pk):
        if not Study.objects.filter(pk=pk).exists():
            return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
        serializer = ExportSelectionUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data

        with transaction.atomic():
            # the study row lock serialises PUTs and freezes the comparison link
            study = lockStudy(pk)
            if study is None:
                return getNotFoundResponse(STUDY_NOT_FOUND_MSG)
            if study.order.status == OrderStatusEnum.CANCELLED.value:
                return getWriteErrorResponse("order_cancelled")
            error, picks = getSelectionPicks(study, data)
            if error is not None:
                return error
            selection = ExportSelection.objects.filter(study=study).first()
            if selection is None:
                selection = ExportSelection(study=study)
            selection.include_annotations = data["include_annotations"]
            selection.updated_by = request.user
            selection.save()
            selection.items.all().delete()  # also drops picks of an older link
            counts = {}
            for field, part in (
                ("items", "current"),
                ("comparison_items", "comparison"),
            ):
                rows = [
                    ExportSelectionItem(selection=selection, instance_id=instance_id)
                    for instance_id in picks[field]
                ]
                ExportSelectionItem.objects.bulk_create(rows)
                counts[part] = len(rows)

            clinical_info_changed = False
            new_info = data.get("clinical_info")
            if new_info is not None:
                info = getattr(selection, "clinical_info", None)
                if info is None:
                    before = [study.order.clinical_indication, "", []]
                    info = ExportClinicalInfo(selection=selection)
                else:
                    before = [info.indication, info.history, info.risk_factors]
                after = [
                    new_info["indication"],
                    new_info["history"],
                    new_info["risk_factors"],
                ]
                clinical_info_changed = before != after
                info.indication, info.history, info.risk_factors = after
                info.updated_by = request.user
                info.save()
            # counts and a flag only: the clinical text is PHI
            recordAudit(
                request,
                audit_actions.EXPORT_SELECTION_UPDATE,
                category=AuditCategory.WRITE,
                target=study,
                changes={
                    "counts": counts,
                    "include_annotations": data["include_annotations"],
                    "clinical_info_changed": clinical_info_changed,
                },
            )
        return getSelectionResponse("Export selection saved", pk)
