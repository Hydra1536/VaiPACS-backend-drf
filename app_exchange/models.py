import uuid

from django.conf import settings
from django.db import models

from app_exchange.enums import Hl7StatusEnum, ResultStatusEnum

# PHI: ExportClinicalInfo.indication and history (free text, scrubbed only on
# export). __str__ never returns them (audit target_repr). Never log the text.


class ExportSelection(models.Model):
    """The images (current + comparison study) chosen to go out with the result."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.OneToOneField(
        "app_imaging.Study", on_delete=models.PROTECT, related_name="export_selection"
    )
    include_annotations = models.BooleanField(default=True)  # current study only
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.pk)


class ExportSelectionItem(models.Model):
    """The part (current / comparison) comes from instance.study, not stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    selection = models.ForeignKey(
        ExportSelection, on_delete=models.CASCADE, related_name="items"
    )
    instance = models.ForeignKey(
        "app_imaging.Instance", on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["selection", "instance"], name="exchange_item_instance_uniq"
            )
        ]

    def __str__(self):
        return str(self.pk)


class ExportClinicalInfo(models.Model):
    """Created by the first selection PUT that carries clinical_info."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    selection = models.OneToOneField(
        ExportSelection, on_delete=models.CASCADE, related_name="clinical_info"
    )
    indication = models.TextField(blank=True)  # max 1000, enforced by the serializer
    history = models.TextField(blank=True)  # max 2000, enforced by the serializer
    risk_factors = models.JSONField(default=list)  # RiskFactorEnum values, no dupes
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.pk)


# ------------------ phase 6: dispatch (docs/system-design-low-level.md §1.2) ------------------
# PseudonymMap is the re-identification key (PHI): never serialised except as the
# patient's own header in the dispatch preview. Hl7Message.body is de-identified.


class PseudonymMap(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient = models.OneToOneField(
        "app_ris.Patient", on_delete=models.PROTECT, related_name="pseudonym"
    )
    given_name = models.CharField(max_length=40)
    family_name = models.CharField(max_length=40)
    code = models.CharField(max_length=12, unique=True)  # PSN-XXXX-XX
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["given_name", "family_name"],
                name="exchange_pseudonym_name_uniq",
            )
        ]

    def __str__(self):
        return str(self.pk)


class StudyExportIdentity(models.Model):
    """The current study's export accession; never created for a comparison study."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.OneToOneField(
        "app_imaging.Study", on_delete=models.PROTECT, related_name="export_identity"
    )
    export_accession = models.CharField(max_length=12, unique=True)  # EXP-XXXXXX
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "study export identities"

    def __str__(self):
        return str(self.pk)


class Dispatch(models.Model):
    """One send of a study's result: a disclosure record, never deleted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.ForeignKey(
        "app_imaging.Study",
        on_delete=models.PROTECT,
        related_name="dispatches",
        db_index=True,
    )
    report_version = models.PositiveIntegerField()
    result_status = models.CharField(
        max_length=1, choices=[(value, value) for value in ResultStatusEnum.getValues()]
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    idempotency_key = models.CharField(max_length=64)  # sha256 hex of the client's key
    attested_at = models.DateTimeField()
    image_count = models.PositiveIntegerField()  # current + comparison
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "dispatches"
        constraints = [
            models.UniqueConstraint(
                fields=["created_by", "idempotency_key"],
                name="exchange_dispatch_idem_uniq",
            )
        ]

    def __str__(self):
        return str(self.pk)


class Hl7Message(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dispatch = models.OneToOneField(
        Dispatch, on_delete=models.CASCADE, related_name="message"
    )
    control_id = models.CharField(max_length=20, unique=True)  # MSH-10, VP-XXXXXXXX
    body = models.TextField()  # ER7, de-identified
    status = models.CharField(
        max_length=10,
        choices=[(value, value) for value in Hl7StatusEnum.getValues()],
        default=Hl7StatusEnum.PENDING.value,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    acked_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=40, null=True, blank=True)  # a code only
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["status", "next_attempt_at"], name="exchange_hl7_status_idx"
            )
        ]

    def __str__(self):
        return str(self.pk)


class ShareToken(models.Model):
    """The one link of a dispatch (manifest + de-identified DICOM stream); only the
    sha256 of the token is stored."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dispatch = models.OneToOneField(
        Dispatch, on_delete=models.CASCADE, related_name="share_token"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    # de-identified, frozen at dispatch time (app_exchange.utils.buildManifest):
    # pseudonym, export UIDs, scrubbed descriptions and annotations; instance ids
    manifest = models.JSONField(default=dict)
    expires_at = models.DateTimeField(db_index=True)
    fetch_count = models.PositiveIntegerField(default=0)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.pk)
