from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from app_ris.enums import (
    ORDER_STATUS_LABELS,
    PROCEDURE_LABELS,
    OrderStatusEnum,
    PriorityEnum,
    ProcedureEnum,
)
from app_ris.models import Order, Patient

# Explicit `fields` everywhere: no mass assignment, minimum necessary PHI out.


# ------------------ patients ------------------


class PatientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Patient
        fields = ["id", "mrn", "first_name", "last_name", "birth_date", "sex"]


class PatientWriteSerializer(serializers.ModelSerializer):
    """POST creates (all fields required); PATCH uses partial=True."""

    class Meta:
        model = Patient
        fields = ["mrn", "first_name", "last_name", "birth_date", "sex"]
        # MRN clashes are a 409 mrn_taken from the view, not a 422
        extra_kwargs: dict[str, dict] = {"mrn": {"validators": []}}

    def validate_birth_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("Birth date can't be in the future.")
        return value


SEARCH_Q_HELP = (
    "2-80 characters. Every word must appear in some column (contains, "
    "case-insensitive); dates in any common format, day first."
)


class PatientListQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        required=False,
        min_length=2,
        max_length=80,
        help_text=SEARCH_Q_HELP,
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page"
    )


# ------------------ orders ------------------


class OrderCreateSerializer(serializers.Serializer):
    patient_id = serializers.PrimaryKeyRelatedField(
        source="patient",
        queryset=Patient.objects.filter(deleted_at__isnull=True),
        pk_field=serializers.UUIDField(),
    )
    procedure = serializers.ChoiceField(
        choices=ProcedureEnum.getValues(),
        default=ProcedureEnum.MRI_BRAIN_STROKE.value,
        help_text="Decides the study's series; omitted: mri_brain_stroke",
    )
    priority = serializers.ChoiceField(choices=PriorityEnum.getValues())
    clinical_indication = serializers.CharField(max_length=1000)
    referring_physician = serializers.CharField(max_length=120)


class OrderCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=200)
    version = serializers.IntegerField(
        min_value=1, help_text="The order's version you last saw"
    )


class OrderUpdateSerializer(serializers.Serializer):
    priority = serializers.ChoiceField(
        choices=PriorityEnum.getValues(),
        required=False,
        help_text="Needs app_ris.change_order; only while the order is open",
    )
    assigned_to = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text=(
            "Reading physician's user id (an active radiologist); null unassigns. "
            "Needs app_ris.assign_order"
        ),
    )
    version = serializers.IntegerField(
        min_value=1, help_text="The order's version you last saw"
    )

    def validate(self, attrs):
        if "priority" not in attrs and "assigned_to" not in attrs:
            raise serializers.ValidationError(
                {"non_field_errors": ["Send priority, assigned_to or both."]}
            )
        return attrs


class ReadingPhysicianSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()


def getUserName(user) -> str:
    return f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email


class ReaderSerializer(serializers.Serializer):
    """A radiologist the case can be assigned to: id and name only (no email, no
    roles; minimum necessary for the assign menu)."""

    id = serializers.IntegerField(source="pk")
    name = serializers.SerializerMethodField()

    def get_name(self, obj) -> str:
        return getUserName(obj)


class OrderBaseSerializer(serializers.ModelSerializer):
    patient = PatientSerializer(read_only=True)
    procedure_label = serializers.SerializerMethodField()
    status_label = serializers.SerializerMethodField()
    reading_physician = serializers.SerializerMethodField()
    # the imaging study (app_imaging, created with the order); select_related("study")
    study_id = serializers.UUIDField(
        source="study.id",
        read_only=True,
        allow_null=True,
        help_text="The order's imaging study; null only if it doesn't exist yet",
    )

    def get_procedure_label(self, obj) -> str:
        return PROCEDURE_LABELS.get(obj.procedure, obj.procedure)

    def get_status_label(self, obj) -> str:
        return ORDER_STATUS_LABELS.get(obj.status, obj.status)

    @extend_schema_field(ReadingPhysicianSerializer(allow_null=True))
    def get_reading_physician(self, obj):
        # select_related("assigned_to")
        user = obj.assigned_to
        return {"id": user.pk, "name": getUserName(user)} if user else None


class OrderDetailSerializer(OrderBaseSerializer):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "accession_number",
            "ris_number",
            "procedure",
            "procedure_label",
            "priority",
            "status",
            "status_label",
            "clinical_indication",
            "referring_physician",
            "cancel_reason",
            "version",
            "created_at",
            "updated_at",
            "created_by_name",
            "reading_physician",
            "patient",
            "study_id",
        ]
        read_only_fields = (
            fields  # response-only: every field is required in the schema
        )

    def get_created_by_name(self, obj) -> str:
        return getUserName(obj.created_by)


class WorklistPatientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Patient
        fields = ["id", "mrn", "first_name", "last_name"]


class WorklistRowSerializer(OrderBaseSerializer):
    """No clinical_indication or birth date: the worklist shows status columns only."""

    patient = WorklistPatientSerializer(read_only=True)  # type: ignore[assignment]  # narrower patient

    class Meta:
        model = Order
        fields = [
            "id",
            "accession_number",
            "ris_number",
            "priority",
            "status",
            "status_label",
            "procedure",
            "procedure_label",
            "created_at",
            "reading_physician",
            "patient",
            "study_id",
            "version",
        ]
        read_only_fields = fields


class WorklistCountsSerializer(serializers.Serializer):
    """Quick-filter chip counts over every page (search and dates applied; the
    status, priority and assigned filters not, so each chip shows its own total)."""

    stat = serializers.IntegerField()
    urgent = serializers.IntegerField()
    ready_to_read = serializers.IntegerField()
    assigned_to_me = serializers.IntegerField()
    final = serializers.IntegerField(help_text="Status reported")


class WorklistResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = WorklistRowSerializer(many=True)
    counts = WorklistCountsSerializer()


class WorklistQuerySerializer(serializers.Serializer):
    status = serializers.CharField(
        required=False,
        help_text=(
            "Comma-separated statuses, e.g. scheduled,ready_for_read. One of: "
            + ", ".join(OrderStatusEnum.getValues())
        ),
    )
    priority = serializers.ChoiceField(choices=PriorityEnum.getValues(), required=False)
    assigned = serializers.ChoiceField(
        choices=["me"],
        required=False,
        help_text="`me`: only orders whose reading physician is you",
    )
    q = serializers.CharField(
        required=False, min_length=2, max_length=80, help_text=SEARCH_Q_HELP
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page (default 25, max 100)"
    )

    def get_fields(self):
        fields = super().get_fields()
        # "from" is a Python keyword, so these can't be class attributes
        fields["from"] = serializers.DateField(
            required=False, help_text="Ordered on or after (YYYY-MM-DD)"
        )
        fields["to"] = serializers.DateField(
            required=False, help_text="Ordered on or before (YYYY-MM-DD)"
        )
        return fields

    def validate_status(self, value):
        statuses = sorted({item.strip() for item in value.split(",") if item.strip()})
        unknown = [item for item in statuses if not OrderStatusEnum.valExists(item)]
        if not statuses or unknown:
            raise serializers.ValidationError(
                f"Use one or more of: {', '.join(OrderStatusEnum.getValues())}"
            )
        return statuses

    def validate(self, attrs):
        date_from, date_to = attrs.get("from"), attrs.get("to")
        if date_from and date_to and date_from > date_to:
            raise serializers.ValidationError({"from": ["Must be on or before 'to'."]})
        return attrs
