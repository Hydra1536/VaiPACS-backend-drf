from rest_framework import serializers

from app_audit.models import AuditCategory, AuditLog, AuditStatus
from app_audit.utils import PURGE_MIN_DAYS


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = [
            "id",
            "created_at",
            "category",
            "action",
            "status",
            "actor",
            "actor_email",
            "target_type",
            "target_id",
            "target_repr",
            "changes",
            "ip",
            "user_agent",
        ]


class AuditLogQuerySerializer(serializers.Serializer):
    actor = serializers.IntegerField(required=False, help_text="Actor user id")
    actor_email = serializers.CharField(
        required=False, help_text="Contains, case-insensitive"
    )
    action = serializers.CharField(
        required=False,
        help_text='Exact ("user.login") or a prefix ending in "." ("role.")',
    )
    category = serializers.ChoiceField(choices=AuditCategory.choices, required=False)
    status = serializers.ChoiceField(choices=AuditStatus.choices, required=False)
    target_type = serializers.CharField(
        required=False, help_text='e.g. "app_ris.order"'
    )
    target_id = serializers.CharField(required=False)
    created_after = serializers.DateTimeField(
        required=False, help_text="ISO date or datetime"
    )
    created_before = serializers.DateTimeField(
        required=False, help_text="ISO date or datetime"
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page"
    )


class AuditPurgePreviewQuerySerializer(serializers.Serializer):
    older_than_days = serializers.IntegerField(
        min_value=PURGE_MIN_DAYS, default=PURGE_MIN_DAYS
    )


class AuditPurgeRequestSerializer(serializers.Serializer):
    older_than_days = serializers.IntegerField(
        min_value=PURGE_MIN_DAYS, default=PURGE_MIN_DAYS
    )
    password = serializers.CharField(help_text="Your current password")


class AuditPurgePreviewSerializer(serializers.Serializer):
    older_than_days = serializers.IntegerField()
    cutoff = serializers.DateTimeField()
    count = serializers.IntegerField()


class AuditPurgeResultSerializer(serializers.Serializer):
    older_than_days = serializers.IntegerField()
    cutoff = serializers.DateTimeField()
    deleted = serializers.IntegerField()


class AuditActionListResponseSerializer(serializers.Serializer):
    msg = serializers.CharField()
    data = serializers.ListField(child=serializers.CharField())  # type: ignore[assignment]
