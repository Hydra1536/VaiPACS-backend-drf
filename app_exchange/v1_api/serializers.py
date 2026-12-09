from django.contrib.auth import get_user_model
from rest_framework import serializers

from app_exchange.enums import (
    ExportPartEnum,
    Hl7StatusEnum,
    ResultStatusEnum,
    RiskFactorEnum,
)
from app_exchange.models import Dispatch
from app_imaging.enums import ANNOTATION_COLORS, SERIES_SLOTS, AnnotationKindEnum
from app_imaging.v1_api.serializers import (
    ComparisonStudySummarySerializer,
    StrictUUIDField,
)
from app_ris.enums import SexEnum

# Explicit fields everywhere. Never the patient's date of birth (owner rule
# 2026-12-01): age goes out only as ageBand().


class ExportSelectionSeriesSerializer(serializers.Serializer):
    """One series of the study and the images picked from it."""

    series_id = serializers.UUIDField()
    description = serializers.CharField(
        allow_blank=True, help_text="DICOM SeriesDescription"
    )
    modality = serializers.CharField(allow_blank=True)
    series_number = serializers.IntegerField(allow_null=True)
    slot = serializers.ChoiceField(
        choices=SERIES_SLOTS, allow_null=True, help_text="The staff tag, or null"
    )
    slot_label = serializers.CharField(
        allow_null=True, help_text="The expected series' label, or null"
    )
    ready_count = serializers.IntegerField()
    instance_ids = serializers.ListField(
        child=serializers.UUIDField(), help_text="Picked images, in viewer order"
    )


class ExportSelectionSeriesInputSerializer(serializers.Serializer):
    # the PUT checks the series is in the part's study and each image in the series
    series_id = StrictUUIDField()
    all = serializers.BooleanField(
        default=False,
        help_text="true: every ready image of the series that isn't flagged "
        "burned-in (instance_ids must be empty)",
    )
    instance_ids = serializers.ListField(
        child=StrictUUIDField(),
        default=list,
        help_text="Ready images of the series; empty with all: false picks nothing",
    )

    def validate(self, attrs):
        if attrs["all"] and attrs["instance_ids"]:
            raise serializers.ValidationError(
                "Send either all: true or instance_ids, not both."
            )
        return attrs


class ExportClinicalInfoSerializer(serializers.Serializer):
    indication = serializers.CharField(allow_blank=True, max_length=1000)
    history = serializers.CharField(allow_blank=True, max_length=2000)
    risk_factors = serializers.ListField(
        child=serializers.ChoiceField(choices=RiskFactorEnum.getValues()),
        help_text="Fixed list, no duplicates; returned in the list's order",
    )

    def validate_risk_factors(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError("Each risk factor may appear only once.")
        return [item for item in RiskFactorEnum.getValues() if item in value]


class ExportPatientSerializer(serializers.Serializer):
    age_band = serializers.CharField(
        help_text='Age on the exam date, e.g. "Age 51"; "Age 90+" from 90'
    )
    sex = serializers.ChoiceField(choices=SexEnum.getValues())


class ExportSelectionCountsSerializer(serializers.Serializer):
    current = serializers.IntegerField()
    comparison = serializers.IntegerField()


class ExportSelectionSerializer(serializers.Serializer):
    include_annotations = serializers.BooleanField(
        help_text="Current-study images only"
    )
    comparison_study = ComparisonStudySummarySerializer(
        allow_null=True, help_text="The study's linked comparison study, or null"
    )
    items = ExportSelectionSeriesSerializer(
        many=True,
        help_text="Current study: each of its series, in viewer order. Before the "
        "first save, every sendable image of the tagged expected series is picked",
    )
    comparison_items = ExportSelectionSeriesSerializer(
        many=True,
        help_text="Linked comparison study: each of its series; empty when none is "
        "linked",
    )
    counts = ExportSelectionCountsSerializer(help_text="Selected images per part")
    clinical_info = ExportClinicalInfoSerializer(
        help_text="Before the first save: the order's indication, empty history"
    )
    patient = ExportPatientSerializer()


class ExportSelectionUpdateSerializer(serializers.Serializer):
    include_annotations = serializers.BooleanField()
    items = ExportSelectionSeriesInputSerializer(
        many=True,
        help_text="This study's series: a whole series (all: true) or ready images",
    )
    comparison_items = ExportSelectionSeriesInputSerializer(
        many=True,
        help_text="The linked comparison study's series: a whole series or images",
    )
    clinical_info = ExportClinicalInfoSerializer(
        required=False, help_text="Omitted: left as it is"
    )


# ------------------ phase 6: dispatch preview, dispatches, shared links ------------------
# The preview holds de-identified data only: the pseudonym, age band, sex and years.


class HighlightedTextSerializer(serializers.Serializer):
    text = serializers.CharField(allow_blank=True, help_text="Scrubbed text")
    highlights = serializers.ListField(
        child=serializers.ListField(
            child=serializers.IntegerField(), min_length=2, max_length=2
        ),
        help_text="[start, end] of each replaced spot in `text` (UTF-16 code units)",
    )


class DispatchHeaderSerializer(serializers.Serializer):
    pseudonym_name = serializers.CharField(help_text='e.g. "Amber Falcon"')
    pseudonym_code = serializers.CharField(help_text='e.g. "PSN-7K3Q-2M"')
    sex = serializers.ChoiceField(choices=SexEnum.getValues())
    age_band = serializers.CharField(help_text='"Age 51", or "Age 90+" from 90')
    exam_year = serializers.IntegerField()
    report_year = serializers.IntegerField()
    export_accession = serializers.CharField(help_text='e.g. "EXP-4H8D2K"')
    procedure_code = serializers.CharField(help_text='OBR-4 code, e.g. "MRBRAIN"')
    procedure = serializers.CharField(help_text="OBR-4 label")
    result_status = serializers.ChoiceField(
        choices=ResultStatusEnum.getValues(),
        help_text="C when an earlier send of an older report version went out",
    )


class PreviewAnnotationSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=AnnotationKindEnum.getValues())
    geometry = serializers.JSONField(help_text="Image-pixel coordinates (LLD §4.6)")
    color = serializers.ChoiceField(choices=ANNOTATION_COLORS)
    measurement_mm = serializers.FloatField(allow_null=True)
    label = HighlightedTextSerializer(allow_null=True)  # type: ignore[assignment]  # a field named label


class PreviewImageSerializer(serializers.Serializer):
    instance_id = serializers.UUIDField(
        help_text="Show it with the staff thumbnail route"
    )
    annotations = PreviewAnnotationSerializer(
        many=True,
        help_text="Current study with annotations included only; else empty",
    )


class PreviewSeriesSerializer(serializers.Serializer):
    """Every series of the part, picked or not: selected_count 0 = not sent."""

    series_id = serializers.UUIDField()
    description = serializers.CharField(
        allow_blank=True, help_text="SeriesDescription, scrubbed (sent like this)"
    )
    modality = serializers.CharField(allow_blank=True)
    series_number = serializers.IntegerField(allow_null=True)
    slot = serializers.ChoiceField(choices=SERIES_SLOTS, allow_null=True)
    slot_label = serializers.CharField(allow_null=True)
    ready_count = serializers.IntegerField()
    selected_count = serializers.IntegerField()
    images = PreviewImageSerializer(many=True, help_text="The selected images")


class PreviewCurrentSerializer(serializers.Serializer):
    include_annotations = serializers.BooleanField()
    age_band = serializers.CharField(help_text="Written into the DICOM as PatientAge")
    series = PreviewSeriesSerializer(many=True)


class PreviewComparisonSerializer(serializers.Serializer):
    exam_year = serializers.IntegerField(
        allow_null=True, help_text="The prior's exam year; null without images"
    )
    age_band = serializers.CharField(
        allow_null=True, help_text="On the prior's exam date; null without images"
    )
    series = PreviewSeriesSerializer(many=True)
    note = serializers.CharField(
        allow_null=True, help_text='"No comparison study available" without images'
    )


class PreviewBlockerSerializer(serializers.Serializer):
    code = serializers.ChoiceField(
        choices=["nothing_selected", "burned_in_image"],
        help_text="The 422 code a send would get (the first blocker)",
    )
    msg = serializers.CharField()
    instance_ids = serializers.ListField(
        child=serializers.UUIDField(),
        help_text="burned_in_image: the flagged images; else empty",
    )


class PreviewClinicalInfoSerializer(serializers.Serializer):
    indication = HighlightedTextSerializer()
    history = HighlightedTextSerializer()
    risk_factors = serializers.ListField(
        child=serializers.CharField(), help_text="Labels, in the fixed list's order"
    )
    age_band = serializers.CharField()
    sex = serializers.ChoiceField(choices=SexEnum.getValues())


class PreviewReportSectionSerializer(HighlightedTextSerializer):
    key = serializers.CharField()
    title = serializers.CharField()


class PreviewReportSerializer(serializers.Serializer):
    sections = PreviewReportSectionSerializer(many=True, help_text="In report order")
    addenda = HighlightedTextSerializer(many=True, help_text="Oldest first")


class DispatchPreviewSerializer(serializers.Serializer):
    header = DispatchHeaderSerializer()
    counts = ExportSelectionCountsSerializer(help_text="Selected images per part")
    blockers = PreviewBlockerSerializer(
        many=True, help_text="Why Send is blocked; empty = ready to send"
    )
    current = PreviewCurrentSerializer()
    comparison = PreviewComparisonSerializer()
    clinical_info = PreviewClinicalInfoSerializer()
    report = PreviewReportSerializer()
    annotation_count = serializers.IntegerField(
        help_text="Annotations a send would put in the manifest now (0 when off)"
    )


class DispatchUserSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()

    class Meta:
        model = get_user_model()
        fields = ["id", "name"]
        read_only_fields = fields

    def get_name(self, obj) -> str:
        return f"{obj.first_name or ''} {obj.last_name or ''}".strip() or obj.email


class DispatchSerializer(serializers.ModelSerializer):
    """Queryset from getDispatchQueryset() (message joined, links_expire_at). No PHI."""

    created_by = DispatchUserSerializer()
    result_status = serializers.ChoiceField(choices=ResultStatusEnum.getValues())
    status = serializers.ChoiceField(
        source="message.status", choices=Hl7StatusEnum.getValues()
    )
    attempts = serializers.IntegerField(source="message.attempts")
    last_error = serializers.CharField(
        source="message.last_error",
        allow_null=True,
        help_text="An error code (e.g. timeout, http_5xx, ack_rejected), or null",
    )
    sent_at = serializers.DateTimeField(source="message.sent_at", allow_null=True)
    acked_at = serializers.DateTimeField(source="message.acked_at", allow_null=True)
    next_attempt_at = serializers.DateTimeField(
        source="message.next_attempt_at", allow_null=True
    )
    links_expire_at = serializers.DateTimeField(
        source="share_token.expires_at",
        allow_null=True,
        help_text="When the share link of this send stops working",
    )

    class Meta:
        model = Dispatch
        fields = [
            "id",
            "created_at",
            "created_by",
            "report_version",
            "result_status",
            "image_count",
            "status",
            "attempts",
            "last_error",
            "sent_at",
            "acked_at",
            "next_attempt_at",
            "links_expire_at",
        ]
        read_only_fields = fields


class DispatchCreateSerializer(serializers.Serializer):
    attest_no_identifiers = serializers.BooleanField(
        default=False,
        help_text="Must be true: the images and text contain no patient identifiers",
    )
    resend = serializers.BooleanField(
        default=False,
        help_text=(
            "Send again: true lets a report version already acknowledged go out "
            "once more, with the current selection and annotations"
        ),
    )


class SharedAnnotationSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=AnnotationKindEnum.getValues())
    geometry = serializers.JSONField()
    label = serializers.CharField(allow_null=True, help_text="Scrubbed")  # type: ignore[assignment]
    measurement_mm = serializers.FloatField(allow_null=True)
    color = serializers.ChoiceField(choices=ANNOTATION_COLORS)


class SharedInstanceSerializer(serializers.Serializer):
    n = serializers.IntegerField(help_text="1..image_count across the manifest")
    url = serializers.CharField(help_text="Streams this image as de-identified DICOM")
    sop_instance_uid = serializers.CharField(help_text="Export UID (2.25.…)")
    rows = serializers.IntegerField(allow_null=True, help_text="Image height in px")
    columns = serializers.IntegerField(allow_null=True, help_text="Image width in px")
    annotations = SharedAnnotationSerializer(
        many=True,
        allow_null=True,
        help_text="Current study, as sent (scrubbed labels, no author); null when "
        "none were sent",
    )


class SharedSeriesSerializer(serializers.Serializer):
    part = serializers.ChoiceField(choices=ExportPartEnum.getValues())
    study_instance_uid = serializers.CharField(help_text="Export UID")
    series_instance_uid = serializers.CharField(help_text="Export UID")
    description = serializers.CharField(allow_blank=True, help_text="Scrubbed")
    modality = serializers.CharField(allow_blank=True)
    series_number = serializers.IntegerField(allow_null=True)
    label = serializers.CharField(  # type: ignore[assignment]  # a field named label
        allow_null=True, help_text="The expected series' label, or null"
    )
    instances = SharedInstanceSerializer(many=True)


class SharedManifestSerializer(serializers.Serializer):
    accession = serializers.CharField(help_text="The export accession (EXP-…)")
    expires_at = serializers.DateTimeField(help_text="The link stops working then")
    image_count = serializers.IntegerField()
    series = SharedSeriesSerializer(many=True, help_text="Current study first")
