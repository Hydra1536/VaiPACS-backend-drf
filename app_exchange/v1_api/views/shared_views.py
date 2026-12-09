"""The public, token-only share link of a dispatch (LLD §4.4, F6.3).

The external system gets one link: a JSON manifest whose image URLs stream each
selected image as DICOM, read from PACS storage and de-identified on the fly
(deid.deidentifyDicom); the stored files never change and nothing is copied out.
The token is a secret: it is never logged (app_conf.logging_conf masks it in the
request path) and only its sha256 is stored. A malformed, unknown or expired token
gets the same 404.
"""

import io
import logging
import re

import pydicom
from django.core.files.storage import default_storage
from django.db.models import F
from django.http import HttpResponse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from drf_spectacular.types import OpenApiTypes
from pydicom.errors import InvalidDicomError

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.swagger_conf import extendSchema, getSwaggerErrorResponse
from app_exchange.deid import deidentifyDicom
from app_exchange.hl7 import getManifestUrl
from app_exchange.models import ShareToken
from app_exchange.utils import hashToken
from app_exchange.v1_api.serializers import SharedManifestSerializer
from app_imaging.enums import InstanceStatusEnum
from app_imaging.models import Instance
from utils_common.base_views import PublicBaseAPIView
from utils_common.response_utils import getNotFoundResponse, getSuccessResponse
from utils_common.swagger_utils import getSwaggerSuccessResponseSerializer

logger = logging.getLogger(__name__)

SHARED_SWAGGER_TAGS = ["exchange - shared link"]
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "Malformed, unknown or expired link, or no such image (always the same response)",
    "Not found",
    "not_found",
)


def iterManifestInstances(manifest):
    """(n, series, instance) for every image of a stored manifest, n = 1..count."""
    n = 0
    for series in manifest.get("series", []):
        for instance in series["instances"]:
            n += 1
            yield n, series, instance


class SharedLinkBaseView(PublicBaseAPIView):
    throttle_scope = "shared_images"

    def perform_content_negotiation(self, request, force=False):
        # a DICOM Accept header must not turn the file into a 406
        return super().perform_content_negotiation(request, force=True)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        response["X-Content-Type-Options"] = "nosniff"
        return response

    def getShareToken(self, token):
        """The live share token, or None (malformed, unknown, expired)."""
        if not TOKEN_RE.fullmatch(token):
            return None
        return ShareToken.objects.filter(
            token_hash=hashToken(token), expires_at__gt=timezone.now()
        ).first()

    def recordFetch(self, request, share, changes):
        now = timezone.now()
        ShareToken.objects.filter(pk=share.pk).update(
            fetch_count=F("fetch_count") + 1, last_fetched_at=now, updated_at=now
        )
        recordAudit(
            request,
            audit_actions.SHARE_TOKEN_FETCH,
            category=AuditCategory.READ,
            target=share,
            target_repr=str(share.pk),  # never the token
            changes=changes,
        )


class SharedManifestView(SharedLinkBaseView):
    @extendSchema(
        tags=SHARED_SWAGGER_TAGS,
        summary="Shared link: manifest (JSON)",
        description=(
            "Public, token only, throttled (`shared_images`). The images of the "
            "dispatch as they were selected when it was sent, per series (current "
            "study first): export UIDs, scrubbed descriptions, image size and, for "
            "current images sent with annotations, the scrubbed annotations. Each "
            "image's `url` streams it as de-identified DICOM. No patient data. "
            "Every fetch is audited (`share_token.fetch`)."
        ),
        add_auth_errors=False,
        add_400_common_errors=False,
        responses={
            200: getSwaggerSuccessResponseSerializer(SharedManifestSerializer),
            404: NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, token):
        share = self.getShareToken(token)
        if share is None:
            return getNotFoundResponse()
        base = getManifestUrl(token)
        rows: list[dict] = []
        n = 0
        for series in share.manifest.get("series", []):
            instances = []
            for instance in series["instances"]:
                n += 1  # the same numbering as iterManifestInstances
                instances.append(
                    {
                        "n": n,
                        "url": f"{base}/instances/{n}",
                        "sop_instance_uid": instance["sop_instance_uid"],
                        "rows": instance["rows"],
                        "columns": instance["columns"],
                        "annotations": instance["annotations"],
                    }
                )
            rows.append(
                {
                    "part": series["part"],
                    "study_instance_uid": series["study_instance_uid"],
                    "series_instance_uid": series["series_instance_uid"],
                    "description": series["description"],
                    "modality": series["modality"],
                    "series_number": series["series_number"],
                    "label": series["label"],
                    "instances": instances,
                }
            )
        data = {
            "accession": share.manifest.get("accession", ""),
            "expires_at": share.expires_at,
            "image_count": n,
            "series": rows,
        }
        self.recordFetch(request, share, {"file": "manifest"})
        return getSuccessResponse("Shared images", SharedManifestSerializer(data).data)


class SharedInstanceView(SharedLinkBaseView):
    @extendSchema(
        tags=SHARED_SWAGGER_TAGS,
        summary="Shared link: one image (de-identified DICOM)",
        description=(
            "Public, token only, throttled (`shared_images`). Image `n` of the "
            "manifest, read from PACS storage and de-identified on the fly: "
            "pseudonym name and code, no birth date or other identifier tag, age "
            "band as PatientAge (`090Y` for 90+), sex kept, export accession and "
            "UIDs, dates cut to YYYY0101, no times, private tags, curves or "
            "overlays; PatientIdentityRemoved = YES. The stored file never changes. "
            "Every fetch is audited (`share_token.fetch`)."
        ),
        add_auth_errors=False,
        add_400_common_errors=False,
        responses={
            (200, "application/dicom"): OpenApiTypes.BINARY,
            404: NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, token, n):
        share = self.getShareToken(token)
        if share is None:
            return getNotFoundResponse()
        found = next(
            (
                (series, instance)
                for index, series, instance in iterManifestInstances(share.manifest)
                if index == n
            ),
            None,
        )
        if found is None:
            return getNotFoundResponse()
        series, item = found
        dicom_key = (
            Instance.objects.filter(
                pk=item["instance_id"],
                status=InstanceStatusEnum.READY.value,
                deleted_at__isnull=True,
            )
            .values_list("dicom_key", flat=True)
            .first()
        )
        if not dicom_key:
            return getNotFoundResponse()
        patient = share.manifest["patient"]
        identity = {
            "patient_name": patient["name"],
            "patient_id": patient["id"],
            "patient_sex": patient["sex"],
            "patient_age": series["age"],
            "accession": series["accession"],
            "study_description": series["study_description"],
            "series_description": series["description"],
            "study_uid": series["study_instance_uid"],
            "series_uid": series["series_instance_uid"],
            "sop_uid": item["sop_instance_uid"],
        }
        # shortcut: the de-identified copy is built in memory (files are <=
        # DICOM_MAX_FILE_MB); stream it in chunks if large multi-frame files arrive
        try:
            with default_storage.open(dicom_key, "rb") as stored:
                dataset = pydicom.dcmread(stored)
            buffer = io.BytesIO()
            deidentifyDicom(dataset, identity).save_as(buffer, enforce_file_format=True)
        except (OSError, InvalidDicomError):
            logger.error("Shared image unreadable: share token %s n=%s", share.pk, n)
            return getNotFoundResponse()
        self.recordFetch(request, share, {"file": "instance", "n": n})
        return HttpResponse(buffer.getvalue(), content_type="application/dicom")
