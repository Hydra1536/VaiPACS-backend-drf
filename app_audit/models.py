from django.conf import settings
from django.db import models
from django.utils import timezone

APPEND_ONLY_MSG = "Audit logs are append-only"


class AuditCategory(models.TextChoices):
    AUTH = "auth"
    WRITE = "write"
    READ = "read"


class AuditStatus(models.TextChoices):
    SUCCESS = "success"
    FAILED = "failed"


class AuditLogQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError(APPEND_ONLY_MSG)

    # queryset .delete() stays: only the purge (rows older than 365 days) uses it


class AuditLog(models.Model):
    """One user activity. Append-only: write with app_audit.utils.recordAudit."""

    created_at = models.DateTimeField(default=timezone.now)
    category = models.CharField(max_length=10, choices=AuditCategory.choices)
    action = models.CharField(max_length=100)
    status = models.CharField(
        max_length=10, choices=AuditStatus.choices, default=AuditStatus.SUCCESS
    )
    # SET_NULL + email snapshot: rows outlive the user
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    actor_email = models.CharField(max_length=254, blank=True)
    target_type = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_repr = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(null=True, blank=True)  # always redacted
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=512, blank=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        # no add/change: rows are only written by code, never edited
        default_permissions = ("view", "delete")
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["actor", "created_at"]),
            models.Index(fields=["target_type", "target_id"]),
            models.Index(fields=["action", "created_at"]),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionError(APPEND_ONLY_MSG)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError(APPEND_ONLY_MSG)

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.action} {self.status}"
