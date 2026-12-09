import uuid

from django.conf import settings
from django.db import models

from app_report.enums import ReportStatusEnum
from app_ris.enums import ProcedureEnum

# PHI: Report.sections and ReportAddendum.text (free-text dictation).
# __str__ never returns them (audit target_repr). Never log the text.


class ReportTemplate(models.Model):
    """Procedure-level section list; never deleted (reports point to it)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, unique=True)
    procedure = models.CharField(
        max_length=40, choices=[(value, value) for value in ProcedureEnum.getValues()]
    )
    # ordered [{"key", "title", "default_text"}]; keys unique, incl. findings + impression
    sections = models.JSONField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["procedure", "is_active"], name="report_template_proc_idx"
            )
        ]

    def __str__(self):
        return str(self.pk)


class Report(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.OneToOneField(
        "app_imaging.Study", on_delete=models.PROTECT, related_name="report"
    )
    # set on the first save, never changed
    template = models.ForeignKey(
        ReportTemplate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    # ordered [{"key", "title", "text"}]; the keys never change after the first save
    sections = models.JSONField()
    status = models.CharField(
        max_length=10,
        choices=[(value, value) for value in ReportStatusEnum.getValues()],
        default=ReportStatusEnum.DRAFT.value,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    signed_at = models.DateTimeField(null=True, blank=True)  # immutable once set
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    version = models.PositiveIntegerField(default=1)  # optimistic lock
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("sign_report", "Can sign a report"),
        ]

    def __str__(self):
        return str(self.pk)


class ReportAddendum(models.Model):
    """Signed when created; never edited."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    report = models.ForeignKey(Report, on_delete=models.PROTECT, related_name="addenda")
    text = models.TextField()  # max 5000, enforced by the serializer
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    signed_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "report addenda"

    def __str__(self):
        return str(self.pk)
