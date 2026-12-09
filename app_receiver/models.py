import uuid

from django.db import models
from django.utils import timezone

# The demo external system (ADR-5): de-identified data only, no FK to core tables.
# raw and manifest_url hold a share token: never log them; the API masks them
# (maskTokens) and never returns the URL.

RESULT_STATUSES = ["F", "C"]


class ReceiverMessage(models.Model):
    """One ORU^R01 received on the inbox, parsed (app_receiver/hl7.py)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    control_id = models.CharField(max_length=20, unique=True)  # MSH-10: dedupe
    raw = models.TextField()  # as received
    message_type = models.CharField(max_length=20)
    result_status = models.CharField(
        max_length=1, choices=[(value, value) for value in RESULT_STATUSES]
    )
    pseudonym_code = models.CharField(max_length=20, blank=True)
    pseudonym_name = models.CharField(max_length=81, blank=True)
    sex = models.CharField(max_length=10, blank=True)
    accession = models.CharField(max_length=20, blank=True)
    procedure = models.CharField(max_length=100, blank=True)
    # OBR-13, "Age 51" / "Age 90+"
    age_band = models.CharField(max_length=10, blank=True)
    exam_year = models.SmallIntegerField(null=True, blank=True)  # OBR-7
    report_year = models.SmallIntegerField(null=True, blank=True)  # OBR-22
    # the CMP OBX-14; null = "No comparison study available"
    comparison_exam_year = models.SmallIntegerField(null=True, blank=True)
    # {indication, history, risk_factors}
    clinical_info = models.JSONField(default=dict)
    # [{key, title, text}], addenda last
    report_sections = models.JSONField(default=list)
    # the IMG OBX share link (holds a token: never logged or returned); the images
    # stay in PACS storage and are read through it on demand. null: none sent
    manifest_url = models.CharField(max_length=500, null=True, blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self):
        return str(self.pk)
