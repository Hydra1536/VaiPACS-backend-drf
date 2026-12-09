from rest_framework import serializers

from app_receiver.enums import ReceiverPartEnum
from app_receiver.models import ReceiverMessage
from app_receiver.utils import maskTokens

MESSAGE_FIELDS = [
    "id",
    "received_at",
    "pseudonym_name",
    "pseudonym_code",
    "accession",
    "result_status",
]


class ReceiverMessageListItemSerializer(serializers.ModelSerializer):
    has_images = serializers.SerializerMethodField()

    class Meta:
        model = ReceiverMessage
        fields = MESSAGE_FIELDS + ["has_images"]

    def get_has_images(self, obj) -> bool:
        """The message carries a share link (the link itself is never returned)."""
        return obj.manifest_url is not None


class ReceivedClinicalInfoSerializer(serializers.Serializer):
    indication = serializers.CharField()
    history = serializers.CharField()
    risk_factors = serializers.ListField(child=serializers.CharField())


class ReceivedReportSectionSerializer(serializers.Serializer):
    key = serializers.CharField()  # lower-case OBX-3.1; "addendum" for addenda
    title = serializers.CharField()
    text = serializers.CharField()


class ReceivedAnnotationSerializer(serializers.Serializer):
    kind = serializers.CharField()
    geometry = serializers.JSONField()
    label = serializers.CharField(allow_null=True)  # type: ignore[assignment]
    measurement_mm = serializers.FloatField(allow_null=True)
    color = serializers.CharField(allow_null=True)


class ReceivedInstanceSerializer(serializers.Serializer):
    n = serializers.IntegerField(help_text="Open it with .../instances/<n> (DICOM)")
    sop_instance_uid = serializers.CharField()
    rows = serializers.IntegerField(allow_null=True)
    columns = serializers.IntegerField(allow_null=True)
    annotations = ReceivedAnnotationSerializer(many=True, allow_null=True)


class ReceivedSeriesSerializer(serializers.Serializer):
    part = serializers.ChoiceField(choices=ReceiverPartEnum.getValues())
    study_instance_uid = serializers.CharField()
    series_instance_uid = serializers.CharField()
    description = serializers.CharField(allow_blank=True)
    modality = serializers.CharField(allow_blank=True)
    series_number = serializers.IntegerField(allow_null=True)
    label = serializers.CharField(allow_null=True)  # type: ignore[assignment]
    instances = ReceivedInstanceSerializer(many=True)


class ReceivedManifestSerializer(serializers.Serializer):
    """The sender's manifest, whitelisted (app_receiver.utils.toCleanManifest)."""

    accession = serializers.CharField(allow_blank=True)
    expires_at = serializers.CharField(help_text="As the sender gave it (ISO 8601)")
    image_count = serializers.IntegerField()
    series = ReceivedSeriesSerializer(many=True, help_text="Current study first")


class ReceiverMessageDetailSerializer(serializers.ModelSerializer):
    """Every parsed field; the share link itself is never returned."""

    clinical_info = ReceivedClinicalInfoSerializer()
    report_sections = ReceivedReportSectionSerializer(many=True)
    raw = serializers.SerializerMethodField()
    has_images = serializers.SerializerMethodField()

    class Meta:
        model = ReceiverMessage
        fields = MESSAGE_FIELDS + [
            "control_id",
            "message_type",
            "sex",
            "procedure",
            "age_band",
            "exam_year",
            "report_year",
            "comparison_exam_year",
            "clinical_info",
            "report_sections",
            "raw",
            "has_images",
        ]

    def get_raw(self, obj) -> str:
        """As received, one segment per line, share tokens masked."""
        segments = obj.raw.replace("\r\n", "\r").replace("\n", "\r").split("\r")
        return maskTokens("\n".join(segments))

    def get_has_images(self, obj) -> bool:
        return obj.manifest_url is not None
