from django.db import IntegrityError, transaction
from rest_framework import status

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory
from app_audit.utils import recordAudit
from app_conf.pagination_conf import CustomPageNumberPagination
from app_conf.swagger_conf import extendSchema, getSwaggerErrorResponse
from app_ris.enums import SEX_LABELS
from app_ris.models import Patient
from app_ris.utils import RisBaseAPIView
from app_ris.v1_api.serializers import (
    PatientListQuerySerializer,
    PatientSerializer,
    PatientWriteSerializer,
)
from utils_common.response_utils import (
    getErrorResponse,
    getNotFoundResponse,
    getSuccessResponse,
    getValidationErrorResponse,
)
from utils_common.search_utils import buildSearchQ
from utils_common.swagger_utils import (
    getSwaggerPaginatedResponseSerializer,
    getSwaggerSuccessResponseSerializer,
)

PATIENTS_SWAGGER_TAGS = ["ris - patients"]
PATIENT_NOT_FOUND_MSG = "Patient not found"
MRN_TAKEN_MSG = "That MRN is already registered."
MRN_TAKEN_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "MRN already registered (case-insensitive)", MRN_TAKEN_MSG, "mrn_taken"
)
PATIENT_NOT_FOUND_SWAGGER_RESPONSE = getSwaggerErrorResponse(
    "No patient with this id", PATIENT_NOT_FOUND_MSG, "not_found"
)


def getMrnTakenResponse():
    return getErrorResponse(MRN_TAKEN_MSG, "mrn_taken", status.HTTP_409_CONFLICT)


def isMrnTaken(mrn, exclude_id=None):
    patients = Patient.objects.filter(mrn__iexact=mrn)
    if exclude_id is not None:
        patients = patients.exclude(pk=exclude_id)
    return patients.exists()


def getActivePatient(pk):
    return Patient.objects.filter(pk=pk, deleted_at__isnull=True).first()


class PatientListCreateView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_ris.view_patient"],
        "POST": ["app_ris.add_patient"],
    }

    @extendSchema(
        # list and detail share a path prefix: name the list explicitly
        operation_id="ris_v1_admin_patients_list",
        tags=PATIENTS_SWAGGER_TAGS,
        summary="Search patients",
        description=(
            "Paginated patients. `q` (2-80 characters): every word must appear "
            "(contains, case-insensitive) in the MRN, first or last name, sex "
            "(Male/Female/Other/Unknown) or date of birth (any common date format, "
            "day first; a year or month and year also work). Results sorted by "
            "name. Without `q`: newest first. Send `q` from the app only; it's "
            "never logged."
        ),
        parameters=[PatientListQuerySerializer],
        add_validation_errors=True,
        responses={200: getSwaggerPaginatedResponseSerializer(PatientSerializer)},
    )
    def get(self, request):
        query = PatientListQuerySerializer(data=request.query_params)
        if not query.is_valid():
            return getValidationErrorResponse(query.errors)
        q = query.validated_data.get("q")

        patients = Patient.objects.filter(deleted_at__isnull=True)
        if q:
            patients = patients.filter(
                buildSearchQ(
                    q,
                    text_fields=("mrn", "first_name", "last_name"),
                    date_fields=("birth_date",),
                    choice_fields=(("sex", SEX_LABELS),),
                )
            ).order_by("last_name", "first_name", "id")
        else:
            patients = patients.order_by("-created_at", "id")

        paginator = CustomPageNumberPagination()
        page = paginator.paginate_queryset(patients, request)
        # PHI list read: record that a search happened, never the search text
        recordAudit(
            request,
            audit_actions.PATIENT_SEARCH,
            category=AuditCategory.READ,
            changes={"has_query": bool(q), "results": len(page or [])},
        )
        return paginator.get_paginated_response(PatientSerializer(page, many=True).data)

    @extendSchema(
        tags=PATIENTS_SWAGGER_TAGS,
        summary="Register a patient",
        description="Create a patient. The MRN must be unique (case-insensitive).",
        request=PatientWriteSerializer,
        add_validation_errors=True,
        responses={
            201: getSwaggerSuccessResponseSerializer(PatientSerializer),
            409: MRN_TAKEN_SWAGGER_RESPONSE,
        },
    )
    def post(self, request):
        serializer = PatientWriteSerializer(data=request.data)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        if isMrnTaken(serializer.validated_data["mrn"]):
            return getMrnTakenResponse()
        try:
            with transaction.atomic():
                patient = serializer.save(created_by=request.user)
                recordAudit(
                    request,
                    audit_actions.PATIENT_CREATE,
                    category=AuditCategory.WRITE,
                    target=patient,
                    target_repr=str(patient.pk),
                )
        except IntegrityError:  # a concurrent create with the same MRN
            return getMrnTakenResponse()
        return getSuccessResponse(
            "Patient registered",
            PatientSerializer(patient).data,
            status.HTTP_201_CREATED,
        )


class PatientDetailView(RisBaseAPIView):
    required_perms = {
        "GET": ["app_ris.view_patient"],
        "PATCH": ["app_ris.change_patient"],
    }

    @extendSchema(
        tags=PATIENTS_SWAGGER_TAGS,
        summary="Retrieve a patient",
        description="A patient's details. Each read is recorded in the audit log.",
        responses={
            200: getSwaggerSuccessResponseSerializer(PatientSerializer),
            404: PATIENT_NOT_FOUND_SWAGGER_RESPONSE,
        },
    )
    def get(self, request, pk):
        patient = getActivePatient(pk)
        if patient is None:
            return getNotFoundResponse(PATIENT_NOT_FOUND_MSG)
        recordAudit(
            request,
            audit_actions.PATIENT_VIEW,
            category=AuditCategory.READ,
            target=patient,
            target_repr=str(patient.pk),
        )
        return getSuccessResponse("Patient details", PatientSerializer(patient).data)

    @extendSchema(
        tags=PATIENTS_SWAGGER_TAGS,
        summary="Update a patient",
        description="Change any of MRN, names, birth date and sex.",
        request=PatientWriteSerializer,
        add_validation_errors=True,
        responses={
            200: getSwaggerSuccessResponseSerializer(PatientSerializer),
            404: PATIENT_NOT_FOUND_SWAGGER_RESPONSE,
            409: MRN_TAKEN_SWAGGER_RESPONSE,
        },
    )
    def patch(self, request, pk):
        patient = getActivePatient(pk)
        if patient is None:
            return getNotFoundResponse(PATIENT_NOT_FOUND_MSG)
        serializer = PatientWriteSerializer(patient, data=request.data, partial=True)
        if not serializer.is_valid():
            return getValidationErrorResponse(serializer.errors)
        new_mrn = serializer.validated_data.get("mrn")
        if new_mrn is not None and isMrnTaken(new_mrn, exclude_id=patient.pk):
            return getMrnTakenResponse()

        # field names only: the values are PHI
        changed = sorted(
            field
            for field, value in serializer.validated_data.items()
            if getattr(patient, field) != value
        )
        try:
            with transaction.atomic():
                patient = serializer.save()
                if changed:
                    recordAudit(
                        request,
                        audit_actions.PATIENT_UPDATE,
                        category=AuditCategory.WRITE,
                        target=patient,
                        target_repr=str(patient.pk),
                        changes={"fields": changed},
                    )
        except IntegrityError:  # a concurrent change to the same MRN
            return getMrnTakenResponse()
        return getSuccessResponse("Patient updated", PatientSerializer(patient).data)
