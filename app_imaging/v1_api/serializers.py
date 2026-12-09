from rest_framework import serializers

from app_imaging.enums import (
    ANNOTATION_COLORS,
    UNMATCHED_REASON_LABELS,
    AnnotationKindEnum,
    BurnedInEnum,
    InstanceStatusEnum,
    SERIES_SLOTS,
    RejectReasonEnum,
    UnmatchedReasonEnum,
)
from app_conf.swagger_conf import ErrorResponseSerializer
from app_imaging.models import Annotation, Instance
from app_ris.enums import OrderStatusEnum, PriorityEnum, ProcedureEnum, SexEnum

# Explicit fields everywhere; no client file name. Staff see the series tags only
# (UID, description, modality, number); patient header values never come out.


# ------------------ study overview ------------------


class SeriesSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    series_instance_uid = serializers.CharField()
    description = serializers.CharField(
        allow_blank=True, help_text="SeriesDescription; may be empty"
    )
    modality = serializers.CharField(allow_blank=True)
    series_number = serializers.IntegerField(allow_null=True)
    slot = serializers.ChoiceField(
        choices=SERIES_SLOTS,
        allow_null=True,
        help_text="The staff tag: which expected series this is; null = untagged",
    )
    slot_label = serializers.CharField(allow_null=True)
    display_order = serializers.IntegerField(
        help_text="1-n: SeriesNumber order (missing last), then upload order"
    )
    ready_count = serializers.IntegerField()
    processing_count = serializers.IntegerField()
    rejected_count = serializers.IntegerField()
    thumbnail_instance_id = serializers.UUIDField(
        allow_null=True, help_text="Middle ready image; null when none is ready"
    )


class ComparisonStudySummarySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    exam_date = serializers.DateField(help_text="The prior order's date")
    accession_number = serializers.CharField()
    ready_count = serializers.IntegerField()


class ExpectedSeriesSerializer(serializers.Serializer):
    slot = serializers.ChoiceField(choices=SERIES_SLOTS)
    # the metaclass moves declared fields out, so Field.label is untouched
    label = serializers.CharField()  # type: ignore[assignment]
    series_id = serializers.UUIDField(
        allow_null=True, help_text="The series tagged with this slot; null = none yet"
    )


class StudyPatientSerializer(serializers.Serializer):
    """Never the birth date: age is shown as a band only."""

    id = serializers.UUIDField()
    mrn = serializers.CharField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    sex = serializers.ChoiceField(choices=SexEnum.getValues())
    age_band = serializers.CharField(help_text='"Age 51"; "Age 90+" from 90')


class StudyOverviewSerializer(serializers.Serializer):
    """Minimum necessary header: patient name + MRN, sex and age band, accession,
    RIS number, procedure, order status."""

    id = serializers.UUIDField()
    order_id = serializers.UUIDField()
    order_version = serializers.IntegerField(
        help_text="Send as `version` to complete/reopen"
    )
    order_status = serializers.ChoiceField(choices=OrderStatusEnum.getValues())
    priority = serializers.ChoiceField(choices=PriorityEnum.getValues())
    accession_number = serializers.CharField()
    ris_number = serializers.CharField(help_text="RIS-000123")
    procedure = serializers.ChoiceField(choices=ProcedureEnum.getValues())
    procedure_label = serializers.CharField()
    patient = StudyPatientSerializer()
    locked = serializers.BooleanField(help_text="Report signed: images are read-only")
    completed = serializers.BooleanField()
    completed_at = serializers.DateTimeField(allow_null=True)
    comparison_study = ComparisonStudySummarySerializer(allow_null=True)
    series = SeriesSummarySerializer(
        many=True, help_text="The uploaded DICOM series, in display order"
    )
    expected_series = ExpectedSeriesSerializer(
        many=True,
        help_text="The procedure's expected series in order, with the tagged series",
    )


class SeriesTagSerializer(serializers.Serializer):
    slot = serializers.ChoiceField(
        choices=SERIES_SLOTS,
        allow_null=True,
        help_text="An expected slot of the order's procedure; null removes the tag",
    )


class ExpectedSeriesMissingDetailsSerializer(serializers.Serializer):
    missing = serializers.ListField(
        child=serializers.CharField(), help_text="Labels of the missing series"
    )


class StudyCompleteErrorSerializer(ErrorResponseSerializer):
    details = ExpectedSeriesMissingDetailsSerializer(
        required=False, help_text="Only with code expected_series_missing"
    )


class StudyStatusChangeSerializer(serializers.Serializer):
    version = serializers.IntegerField(
        min_value=1,
        required=False,
        help_text="The order_version you last saw; stale -> 409 edit_conflict",
    )


# ------------------ instances ------------------


class InstanceUploadSerializer(serializers.Serializer):
    file = serializers.FileField(
        allow_empty_file=False, help_text="One DICOM Part 10 file (.dcm)"
    )


class InstanceUploadResultSerializer(serializers.Serializer):
    instance_id = serializers.UUIDField()
    series_id = serializers.UUIDField(help_text="The series it joined (by its UID)")
    status = serializers.ChoiceField(choices=InstanceStatusEnum.getValues())


class InstanceListQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=InstanceStatusEnum.getValues(), required=False
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page (default and max 1000)"
    )

    def get_fields(self):
        fields = super().get_fields()
        # "fields" would shadow Serializer.fields as a class attribute
        fields["fields"] = serializers.ChoiceField(
            choices=["viewer"],
            required=False,
            help_text=(
                "`viewer`: the viewer manifest (ready images only; the open is "
                "audited as series.view)"
            ),
        )
        return fields


class InstanceListItemSerializer(serializers.ModelSerializer):
    status = serializers.ChoiceField(choices=InstanceStatusEnum.getValues())
    reject_reason = serializers.ChoiceField(
        choices=RejectReasonEnum.getValues(), allow_null=True
    )
    burned_in = serializers.ChoiceField(choices=BurnedInEnum.getValues())
    frames = serializers.IntegerField(
        source="number_of_frames", help_text="Frames in the file (>1: multi-frame)"
    )
    window_center = serializers.FloatField(
        allow_null=True, help_text="The header's first WindowCenter, or null"
    )
    window_width = serializers.FloatField(
        allow_null=True, help_text="The header's first WindowWidth (> 0), or null"
    )
    image_position_patient = serializers.ListField(
        child=serializers.FloatField(),
        min_length=3,
        max_length=3,
        allow_null=True,
        help_text="ImagePositionPatient: the first pixel's centre, patient mm "
        "(x, y, z); null with the orientation when either is missing or invalid",
    )
    image_orientation_patient = serializers.ListField(
        child=serializers.FloatField(),
        min_length=6,
        max_length=6,
        allow_null=True,
        help_text="ImageOrientationPatient: row then column direction cosines "
        "(unit, orthogonal, 6 dp), or null",
    )
    frame_of_reference_uid = serializers.CharField(
        allow_null=True,
        help_text="FrameOfReferenceUID; images sharing it share patient space, or null",
    )

    class Meta:
        model = Instance
        fields = [
            "id",
            "status",
            "reject_reason",
            "instance_number",
            "sort_key",
            "rows",
            "columns",
            "frames",
            "window_center",
            "window_width",
            "pixel_spacing_row_mm",
            "pixel_spacing_col_mm",
            "image_position_patient",
            "image_orientation_patient",
            "frame_of_reference_uid",
            "burned_in",
            "created_at",
        ]
        read_only_fields = fields


# ------------------ comparison ------------------


class PriorStudySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    exam_date = serializers.DateField()
    accession_number = serializers.CharField()
    ready_count = serializers.IntegerField()
    is_suggested = serializers.BooleanField(help_text="True on the newest prior only")


class StrictUUIDField(serializers.UUIDField):
    """DRF's UUIDField also accepts integers (UUID(int=5)); ids here must be strings."""

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid", value=data)
        return super().to_internal_value(data)


class ComparisonUpdateSerializer(serializers.Serializer):
    comparison_study_id = StrictUUIDField(
        allow_null=True, help_text="A prior study of the same patient; null clears"
    )


# ------------------ import by accession and the Mismatch worklist ------------------


class ImportResultSerializer(serializers.Serializer):
    """`result` tells which fields are present."""

    result = serializers.ChoiceField(choices=["matched", "unmatched", "duplicate"])
    # result = "matched"; "duplicate" in a study: instance_id (the existing image),
    # study_id and accession
    instance_id = serializers.UUIDField(required=False)
    series_id = serializers.UUIDField(required=False)
    study_id = serializers.UUIDField(required=False)
    accession = serializers.CharField(
        required=False, help_text="The matched order's accession number"
    )
    # result = "unmatched"; "duplicate" in a Mismatch row: unmatched_id only
    unmatched_id = serializers.UUIDField(
        required=False, help_text="The Mismatch worklist row it joined"
    )
    reason = serializers.ChoiceField(
        choices=UnmatchedReasonEnum.getValues(), required=False
    )


class UnmatchedListQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        required=False,
        min_length=2,
        max_length=80,
        help_text=(
            "2-80 characters. Every word must appear in some column (contains, "
            "case-insensitive); dates in any common format, day first."
        ),
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page (default 25, max 100)"
    )


class UnmatchedListItemSerializer(serializers.Serializer):
    """Header values as read from the files (PHI)."""

    id = serializers.UUIDField()
    patient_name = serializers.CharField(
        allow_blank=True, help_text="PatientName as read (DICOM `Last^First`)"
    )
    patient_id = serializers.CharField(allow_blank=True, help_text="MRN as read")
    accession_number = serializers.CharField(allow_blank=True)
    study_instance_uid = serializers.CharField(allow_blank=True)
    reason = serializers.ChoiceField(choices=UnmatchedReasonEnum.getValues())
    reason_label = serializers.SerializerMethodField()
    received_at = serializers.DateTimeField(help_text="First file received")
    instance_count = serializers.IntegerField()

    def get_reason_label(self, obj) -> str:
        return UNMATCHED_REASON_LABELS[obj.reason]


class UnmatchedAttachSerializer(serializers.Serializer):
    order_id = StrictUUIDField(help_text="The order whose study gets the files")


class UnmatchedAttachResultSerializer(serializers.Serializer):
    order_id = serializers.UUIDField()
    study_id = serializers.UUIDField()
    instance_count = serializers.IntegerField(
        help_text="Files queued for processing (poll the study overview)"
    )


# ------------------ annotations ------------------

LABEL_HELP = "Optional short note (max 120); rendered as plain text"
GEOMETRY_HELP = (
    "Image-pixel coordinates, shape per `kind` (LLD §4.6): arrow/line "
    '`{"from": [x, y], "to": [x, y]}`, circle `{"center": [x, y], "radius": r}`, '
    'rect `{"x", "y", "w", "h"}`, polygon (3-200) / freehand (2-2000) '
    '`{"points": [[x, y], ...]}`. Max 64 KB'
)
FRAME_HELP = "0-based frame of a multi-frame image (below its `frames`); 0 otherwise"


class AnnotationCreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=AnnotationKindEnum.getValues())
    geometry = serializers.JSONField(help_text=GEOMETRY_HELP)
    label = serializers.CharField(  # type: ignore[assignment]
        max_length=120,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text=LABEL_HELP,
    )
    color = serializers.ChoiceField(
        choices=ANNOTATION_COLORS, default=ANNOTATION_COLORS[0]
    )
    frame = serializers.IntegerField(min_value=0, default=0, help_text=FRAME_HELP)


class AnnotationUpdateSerializer(serializers.Serializer):
    geometry = serializers.JSONField(required=False, help_text=GEOMETRY_HELP)
    frame = serializers.IntegerField(min_value=0, required=False, help_text=FRAME_HELP)
    label = serializers.CharField(  # type: ignore[assignment]
        max_length=120,
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text=LABEL_HELP,
    )
    color = serializers.ChoiceField(choices=ANNOTATION_COLORS, required=False)
    version = serializers.IntegerField(
        min_value=1, help_text="The version you last saw; stale -> 409 edit_conflict"
    )


class AnnotationSerializer(serializers.ModelSerializer):
    kind = serializers.ChoiceField(choices=AnnotationKindEnum.getValues())
    color = serializers.ChoiceField(choices=ANNOTATION_COLORS)
    measurement_mm = serializers.DecimalField(
        max_digits=9,
        decimal_places=2,
        allow_null=True,
        help_text="Lines only, computed by the server; null without pixel spacing",
    )
    author_name = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField(
        help_text="True for the caller's own shapes: only those can be edited"
    )

    class Meta:
        model = Annotation
        fields = [
            "id",
            "kind",
            "frame",
            "geometry",
            "label",
            "measurement_mm",
            "color",
            "version",
            "author_name",
            "is_mine",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_author_name(self, obj) -> str:
        user = obj.author
        return f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email

    def get_is_mine(self, obj) -> bool:
        return obj.author_id == self.context["request"].user.pk
