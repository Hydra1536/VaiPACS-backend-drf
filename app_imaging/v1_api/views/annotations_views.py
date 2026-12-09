from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse
from rest_framework import status
from rest_framework.response import Response

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import getChanges, getSnapshot, recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import (
    extendSchema,
    getSwaggerErrorResponse,
    getSwaggerErrorsResponse,
)
from app_imaging.enums import AnnotationKindEnum, InstanceStatusEnum
from app_imaging.models import Annotation, Instance
from app_imaging.utils import computeRulerMm, validateGeometry
from app_imaging.v1_api.serializers import (
    AnnotationCreateSerializer,
    AnnotationSerializer,
    AnnotationUpdateSerializer,
)
from app_ris.utils import RisBaseAPIView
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

ANNOTATIONS_SWAGGER_TAGS = ["imaging - annotations"]
INSTANCE_NOT_FOUND_MSG = "Image not found"
ANNOTATION_NOT_FOUND_MSG = "Annotation not found"
NOT_AUTHOR_MSG = "Only the author can do this."
EDIT_CONFLICT_MSG = "Someone else changed this. Reload and try again."
NOT_AUTHOR_SWAGGER_RESPONSE = getSwaggerErrorsResponse(
    "Missing permission, or not the annotation's author",
    ("You do not have permission to perform this action.", "permission_denied"),
    (NOT_AUTHOR_MSG, "not_author"),
)
ANNOTATION_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No annotation with this id", ANNOTATION_NOT_FOUND_MSG, "not_found"
)
# audit snapshot fields; the label is PHI free text and only flagged as changed
AUDITED_FIELDS = ["geometry", "color", "measurement_mm", "frame"]
FRAME_OUT_OF_RANGE_MSG = "This image has no such frame."


class AnnotationPagination(CustomPageNumberPagination):
    page_size = 200  # every shape of one image in one call


def getAnnotationQueryset():
    """Live annotations on live images, with the author (for author_name)."""
    return Annotation.objects.select_related("author", "instance").filter(
        deleted_at__isnull=True, instance__deleted_at__isnull=True
    )


def lockAnnotation(pk):
    """The annotation row-locked (call inside transaction.atomic), or None."""
    return getAnnotationQueryset().select_for_update(of=("self",)).filter(pk=pk).first()


def getNotAuthorResponse(request, action, annotation):
    """403 not_author, audited as a failed attempt."""
    recordAudit(
        request,
        action,
        category=AuditCategory.WRITE,
        status=AuditStatus.FAILED,
        target=annotation,
        changes={"reason": "not_author"},
    )
    return getErrorResponse(NOT_AUTHOR_MSG, "not_author", status.HTTP_403_FORBIDDEN)


class InstanceAnnotationsView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_imaging.view_annotation"],
        "POST": ["app_imaging.add_annotation"],
    }

    def getInstance(self, pk):
        return Instance.objects.filter(
            pk=pk, deleted_at__isnull=True, status=InstanceStatusEnum.READY.value
        ).first()

    @extendSchema(
        # list and create share a path: name the list explicitly
        operation_id="imaging_v1_admin_instances_annotations_list",
        tags=ANNOTATIONS_SWAGGER_TAGS,
        summary="Annotations of an image",
        description=(
            "Every live shape on a ready image, oldest first, 200 per page. Each "
            "successful list read is audited as `annotation.view` against the "
            "image UUID only."
        ),
        parameters=[getSwaggerQueryParamsSerializer()],
        responses={
            200: getSwaggerPaginatedResponseSerializer(AnnotationSerializer),
            404: getSwaggerErrorResponse(
                "No ready image with this id", INSTANCE_NOT_FOUND_MSG, "not_found"
            ),
        },
    )
    def get(self, request, pk):
        instance = self.getInstance(pk)
        if instance is None:
            return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)
        annotations = getAnnotationQueryset().filter(instance=instance)
        paginator = AnnotationPagination()
        page = paginator.paginate_queryset(
            annotations.order_by("created_at", "id"), request
        )
        data = AnnotationSerializer(page, many=True, context={"request": request}).data
        recordAudit(
            request,
            audit_actions.ANNOTATION_VIEW,
            category=AuditCategory.READ,
            target=instance,
            target_repr=str(instance.pk),
        )
        return paginator.get_paginated_response(data)

    @extendSchema(
        tags=ANNOTATIONS_SWAGGER_TAGS,
        summary="Draw an annotation",
        description=(
            "One shape on a ready image, owned by the caller. `geometry` is checked "
            "per `kind` and against the image size. For `line` the server computes "
            "`measurement_mm` from the pixel spacing (null without it). Signing the "
            "report does not lock annotations."
        ),
        request=AnnotationCreateSerializer,
        add_validation_errors=True,
        responses={
            201: getSwaggerSuccessResponseSerializer(AnnotationSerializer),
            404: getSwaggerErrorResponse(
                "No ready image with this id", INSTANCE_NOT_FOUND_MSG, "not_found"
            ),
        },
    )
    def post(self, request, pk):
        instance = self.getInstance(pk)
        if instance is None:
            return getNotFoundResponse(INSTANCE_NOT_FOUND_MSG)
        serializer = AnnotationCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data
        error = validateGeometry(
            data["kind"], data["geometry"], instance.rows, instance.columns
        )
        if error:
            return getValidationErrorResponse({"geometry": [error]})
        if data["frame"] >= instance.number_of_frames:
            return getValidationErrorResponse({"frame": [FRAME_OUT_OF_RANGE_MSG]})

        annotation = Annotation.objects.create(
            instance=instance,
            author=request.user,
            kind=data["kind"],
            frame=data["frame"],
            geometry=data["geometry"],
            label=data.get("label") or None,
            color=data["color"],
            measurement_mm=(
                computeRulerMm(data["geometry"], instance)
                if data["kind"] == AnnotationKindEnum.LINE.value
                else None
            ),
        )
        # never the label text: it can hold patient details
        recordAudit(
            request,
            audit_actions.ANNOTATION_CREATE,
            category=AuditCategory.WRITE,
            target=annotation,
            changes={"kind": annotation.kind, "has_label": bool(annotation.label)},
        )
        return getSuccessResponse(
            "Annotation saved",
            AnnotationSerializer(annotation, context={"request": request}).data,
            status.HTTP_201_CREATED,
        )


class AnnotationDetailView(RisBaseAPIView):
    required_perms = {
        "PATCH": ["app_imaging.change_annotation"],
        "DELETE": ["app_imaging.delete_annotation"],
    }

    @extendSchema(
        tags=ANNOTATIONS_SWAGGER_TAGS,
        summary="Edit an annotation",
        description=(
            "Author only. Send the `version` you last saw; a stale one is 409 "
            "`edit_conflict`. Each change bumps `version`; a `line` gets its "
            "`measurement_mm` recomputed. Nothing changed: 200 with the same version."
        ),
        request=AnnotationUpdateSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(AnnotationSerializer),
            403: NOT_AUTHOR_SWAGGER_RESPONSE,
            404: ANNOTATION_NOT_FOUND_SWAGGER_RESPONSE,
            409: getSwaggerErrorResponse(
                "Stale `version`", EDIT_CONFLICT_MSG, "edit_conflict"
            ),
        },
    )
    def patch(self, request, pk):
        if not getAnnotationQueryset().filter(pk=pk).exists():
            return getNotFoundResponse(ANNOTATION_NOT_FOUND_MSG)
        serializer = AnnotationUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        data = serializer.validated_data

        with transaction.atomic():
            annotation = lockAnnotation(pk)
            if annotation is None:  # deleted meanwhile
                return getNotFoundResponse(ANNOTATION_NOT_FOUND_MSG)
            if annotation.author_id != request.user.pk:
                return getNotAuthorResponse(
                    request, audit_actions.ANNOTATION_UPDATE, annotation
                )
            if annotation.version != data["version"]:
                return getErrorResponse(
                    EDIT_CONFLICT_MSG, "edit_conflict", status.HTTP_409_CONFLICT
                )
            instance = annotation.instance
            if "geometry" in data:
                error = validateGeometry(
                    annotation.kind, data["geometry"], instance.rows, instance.columns
                )
                if error:
                    return getValidationErrorResponse({"geometry": [error]})
            if data.get("frame", 0) >= instance.number_of_frames:
                return getValidationErrorResponse({"frame": [FRAME_OUT_OF_RANGE_MSG]})

            before = getSnapshot(annotation, AUDITED_FIELDS)
            old_label = annotation.label
            if "geometry" in data:
                annotation.geometry = data["geometry"]
                if annotation.kind == AnnotationKindEnum.LINE.value:
                    annotation.measurement_mm = computeRulerMm(
                        annotation.geometry, instance
                    )
            if "label" in data:
                annotation.label = data["label"] or None
            if "color" in data:
                annotation.color = data["color"]
            if "frame" in data:
                annotation.frame = data["frame"]
            changes = getChanges(
                before, getSnapshot(annotation, AUDITED_FIELDS), summarize=("geometry",)
            )
            if annotation.label != old_label:
                changes["label_changed"] = True  # never the text (PHI)
            if changes:
                annotation.version += 1
                annotation.save(
                    update_fields=[*AUDITED_FIELDS, "label", "version", "updated_at"]
                )
                recordAudit(
                    request,
                    audit_actions.ANNOTATION_UPDATE,
                    category=AuditCategory.WRITE,
                    target=annotation,
                    changes=changes,
                )
        return getSuccessResponse(
            "Annotation updated",
            AnnotationSerializer(annotation, context={"request": request}).data,
        )

    @extendSchema(
        tags=ANNOTATIONS_SWAGGER_TAGS,
        summary="Delete an annotation",
        description="Author only. Soft delete: the shape disappears from every list.",
        responses={
            204: OpenApiResponse(description="Deleted"),
            403: NOT_AUTHOR_SWAGGER_RESPONSE,
            404: ANNOTATION_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def delete(self, request, pk):
        with transaction.atomic():
            annotation = lockAnnotation(pk)
            if annotation is None:
                return getNotFoundResponse(ANNOTATION_NOT_FOUND_MSG)
            if annotation.author_id != request.user.pk:
                return getNotAuthorResponse(
                    request, audit_actions.ANNOTATION_DELETE, annotation
                )
            annotation.deleted_at = timezone.now()
            annotation.save(update_fields=["deleted_at", "updated_at"])
            recordAudit(
                request,
                audit_actions.ANNOTATION_DELETE,
                category=AuditCategory.WRITE,
                target=annotation,
                changes={"deleted": [False, True]},
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
