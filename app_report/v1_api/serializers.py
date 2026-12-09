from django.contrib.auth import get_user_model
from rest_framework import serializers

from app_imaging.v1_api.serializers import StrictUUIDField
from app_report.enums import ReportStatusEnum
from app_report.models import Report, ReportAddendum, ReportTemplate
from app_ris.enums import ProcedureEnum

# Explicit fields everywhere. Report text is PHI: it goes out only in these
# responses, never in audit rows or logs (lengths only).

SECTION_TEXT_MAX = 20000
ADDENDUM_TEXT_MAX = 5000


# ------------------ templates ------------------


class ReportTemplateSectionSerializer(serializers.Serializer):
    key = serializers.CharField()
    title = serializers.CharField()
    default_text = serializers.CharField(allow_blank=True)


class ReportTemplateSerializer(serializers.ModelSerializer):
    procedure = serializers.ChoiceField(choices=ProcedureEnum.getValues())
    sections = ReportTemplateSectionSerializer(many=True, help_text="In display order")

    class Meta:
        model = ReportTemplate
        fields = ["id", "name", "procedure", "sections"]
        read_only_fields = fields


class ReportTemplateListQuerySerializer(serializers.Serializer):
    procedure = serializers.ChoiceField(
        choices=ProcedureEnum.getValues(), required=False
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page"
    )


# ------------------ report ------------------


class ReportUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = get_user_model()
        fields = ["id", "first_name", "last_name"]
        read_only_fields = fields


class ReportSectionSerializer(serializers.Serializer):
    key = serializers.CharField()
    title = serializers.CharField()
    text = serializers.CharField(allow_blank=True)


class ReportAddendumSerializer(serializers.ModelSerializer):
    author = ReportUserSerializer()

    class Meta:
        model = ReportAddendum
        fields = ["id", "text", "author", "signed_at"]
        read_only_fields = fields


class ReportSerializer(serializers.ModelSerializer):
    study_id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=ReportStatusEnum.getValues())
    version = serializers.IntegerField(
        help_text="Send as `version` with the next save or sign"
    )
    template_id = serializers.UUIDField(allow_null=True)
    template_name = serializers.CharField(source="template.name", allow_null=True)
    sections = ReportSectionSerializer(many=True, help_text="In display order")
    author = ReportUserSerializer(help_text="The first saver; only they can sign")
    signed_by = ReportUserSerializer(allow_null=True)
    addenda = ReportAddendumSerializer(many=True, help_text="Oldest first")

    class Meta:
        model = Report
        fields = [
            "id",
            "study_id",
            "status",
            "version",
            "template_id",
            "template_name",
            "sections",
            "author",
            "signed_at",
            "signed_by",
            "addenda",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ReportSectionInputSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=50)
    text = serializers.CharField(
        allow_blank=True, max_length=SECTION_TEXT_MAX, trim_whitespace=False
    )


class ReportSaveSerializer(serializers.Serializer):
    sections = ReportSectionInputSerializer(
        many=True,
        allow_empty=False,
        help_text="Every section of the report once (any order): the same keys as stored",
    )
    version = serializers.IntegerField(
        min_value=1,
        required=False,
        help_text=(
            "The report's `version` you last saw; required once a draft exists "
            "(missing or stale -> 409 edit_conflict). Omit on the first save."
        ),
    )
    template_id = StrictUUIDField(
        required=False,
        help_text=(
            "First save only (ignored later): an active template for the order's "
            "procedure. Omitted: the single active template, else Findings + Impression."
        ),
    )

    def validate_sections(self, value):
        keys = [item["key"] for item in value]
        if len(keys) != len(set(keys)):
            raise serializers.ValidationError("Each section key may appear only once.")
        return value


class ReportSignSerializer(serializers.Serializer):
    version = serializers.IntegerField(
        min_value=1, help_text="The report's `version`; stale -> 409 edit_conflict"
    )


class ReportAddendumCreateSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=ADDENDUM_TEXT_MAX)
