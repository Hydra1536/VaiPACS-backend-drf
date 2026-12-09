import uuid

from django.conf import settings
from django.db import models
from pydicom.uid import generate_uid

from app_imaging.enums import (
    ANNOTATION_COLORS,
    AnnotationKindEnum,
    BurnedInEnum,
    InstanceStatusEnum,
    SERIES_SLOTS,
    RejectReasonEnum,
    UnmatchedReasonEnum,
)

# PHI: Study.study_instance_uid, Series.series_instance_uid and
# Instance.sop_instance_uid (DICOM UIDs). Storage keys hold UUIDs only. __str__
# never returns PHI (audit target_repr).


class Study(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(
        "app_ris.Order", on_delete=models.PROTECT, related_name="study"
    )
    # our own UID: processInstance writes it into every stored file's header
    study_instance_uid = models.CharField(
        max_length=64, null=True, blank=True, default=generate_uid
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    # set when the report is signed (phase 5): images and the comparison link freeze
    locked_at = models.DateTimeField(null=True, blank=True)
    comparison_study = models.ForeignKey(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "studies"
        permissions = [
            ("set_comparison_study", "Can link a comparison (prior) study"),
        ]
        indexes = [
            models.Index(fields=["study_instance_uid"], name="imaging_study_uid_idx"),
        ]

    def __str__(self):
        return str(self.pk)


class Series(models.Model):
    """One DICOM series of the study, created by the first upload carrying its
    SeriesInstanceUID. `slot` is the staff tag naming which expected series it is."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name="series")
    series_instance_uid = models.CharField(max_length=64)
    description = models.CharField(max_length=64, blank=True, default="")
    modality = models.CharField(max_length=16, blank=True, default="")
    series_number = models.IntegerField(null=True, blank=True)
    # one of the order's procedure's slots (app_imaging.enums.PROCEDURE_SERIES)
    slot = models.CharField(
        max_length=20,
        choices=[(value, value) for value in SERIES_SLOTS],
        null=True,
        blank=True,
    )
    display_order = models.PositiveSmallIntegerField()  # upload order, 1-n
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "series"
        indexes = [
            models.Index(fields=["series_instance_uid"], name="imaging_series_uid_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["study", "series_instance_uid"],
                name="imaging_series_study_uid_uniq",
            ),
            models.UniqueConstraint(
                fields=["study", "slot"],
                condition=models.Q(slot__isnull=False),
                name="imaging_series_study_slot_uniq",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class Instance(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    series = models.ForeignKey(
        Series, on_delete=models.CASCADE, related_name="instances"
    )
    # denormalised for the per-study SOP Instance UID constraint
    study = models.ForeignKey(Study, on_delete=models.CASCADE, related_name="instances")
    sop_instance_uid = models.CharField(max_length=64, null=True, blank=True)
    instance_number = models.IntegerField(null=True, blank=True)
    sort_key = models.IntegerField(default=0)
    rows = models.PositiveIntegerField(null=True, blank=True)
    columns = models.PositiveIntegerField(null=True, blank=True)
    number_of_frames = models.PositiveIntegerField(default=1)  # >1: uncompressed cine
    slice_location = models.FloatField(null=True, blank=True)
    # first value of the header's WindowCenter / WindowWidth (viewer default window)
    window_center = models.FloatField(null=True, blank=True)
    window_width = models.FloatField(null=True, blank=True)
    pixel_spacing_row_mm = models.DecimalField(
        max_digits=9, decimal_places=5, null=True, blank=True
    )
    pixel_spacing_col_mm = models.DecimalField(
        max_digits=9, decimal_places=5, null=True, blank=True
    )
    # top-level header geometry for the 3D cursor and reference lines, null when
    # missing or invalid (readInstanceGeometry); PHI zone: never logged
    image_position_patient = models.JSONField(null=True, blank=True)  # [x, y, z] mm
    # [row cosines x3, column cosines x3]
    image_orientation_patient = models.JSONField(null=True, blank=True)
    frame_of_reference_uid = models.CharField(max_length=64, null=True, blank=True)
    burned_in = models.CharField(
        max_length=10,
        choices=[(value, value) for value in BurnedInEnum.getValues()],
        default=BurnedInEnum.UNKNOWN.value,
    )
    dicom_key = models.CharField(max_length=255)
    # legacy full-size PNG: no longer written (the viewer reads the DICOM itself)
    png_key = models.CharField(max_length=255, null=True, blank=True)
    thumb_key = models.CharField(max_length=255, null=True, blank=True)
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    status = models.CharField(
        max_length=12,
        choices=[(value, value) for value in InstanceStatusEnum.getValues()],
        default=InstanceStatusEnum.PROCESSING.value,
    )
    reject_reason = models.CharField(
        max_length=40,
        choices=[(value, value) for value in RejectReasonEnum.getValues()],
        null=True,
        blank=True,
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    deleted_at = models.DateTimeField(null=True, blank=True)  # soft delete only
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("import_images", "Can import images matched to orders by accession"),
        ]
        indexes = [
            models.Index(
                fields=["series", "sort_key"], name="imaging_instance_sort_idx"
            ),
            models.Index(fields=["status"], name="imaging_instance_status_idx"),
            models.Index(fields=["sop_instance_uid"], name="imaging_instance_sop_idx"),
        ]
        constraints = [
            # the import sets the UID on create; deleted and rejected rows free it
            # for a re-send
            models.UniqueConstraint(
                fields=["study", "sop_instance_uid"],
                condition=models.Q(deleted_at__isnull=True)
                & ~models.Q(status=InstanceStatusEnum.REJECTED.value),
                name="imaging_instance_sop_uniq",
            )
        ]

    def __str__(self):
        return str(self.pk)


class UnmatchedStudy(models.Model):
    """Imported files that matched no writable order (the Mismatch worklist), one
    row per header StudyInstanceUID + AccessionNumber. PHI: every header value
    below is stored as read; __str__ returns the pk only."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient_name = models.CharField(max_length=200, blank=True, default="")
    patient_id = models.CharField(max_length=64, blank=True, default="")  # MRN as read
    accession_number = models.CharField(max_length=64, blank=True, default="")
    study_instance_uid = models.CharField(max_length=64, blank=True, default="")
    reason = models.CharField(
        max_length=20,
        choices=[(value, value) for value in UnmatchedReasonEnum.getValues()],
    )
    received_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "unmatched studies"
        # no add/change: rows come from the import, leave by attach or discard
        default_permissions = ("view", "delete")
        permissions = [
            ("attach_unmatchedstudy", "Can attach an unmatched study to an order"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["study_instance_uid", "accession_number"],
                name="imaging_unmatched_study_uniq",
            )
        ]

    def __str__(self):
        return str(self.pk)


class UnmatchedInstance(models.Model):
    """One stored file of an UnmatchedStudy: unmatched/<study uuid>/<uuid>.dcm."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    unmatched_study = models.ForeignKey(
        UnmatchedStudy, on_delete=models.CASCADE, related_name="instances"
    )
    file_key = models.CharField(max_length=255)
    sop_instance_uid = models.CharField(max_length=64, blank=True, default="")  # PHI
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["unmatched_study", "sop_instance_uid"],
                name="imaging_unmatched_inst_sop_idx",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class Annotation(models.Model):
    """One vector shape on one image, in image-pixel coordinates (LLD §4.6)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instance = models.ForeignKey(
        Instance, on_delete=models.CASCADE, related_name="annotations"
    )
    frame = models.PositiveIntegerField(default=0)  # 0-based; multi-frame images
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(
        max_length=10,
        choices=[(value, value) for value in AnnotationKindEnum.getValues()],
    )
    geometry = models.JSONField()
    # PHI: free text (scrubbed on export); never logged or put in audit changes
    label = models.CharField(max_length=120, null=True, blank=True)
    measurement_mm = models.DecimalField(
        max_digits=9, decimal_places=2, null=True, blank=True
    )
    color = models.CharField(
        max_length=7, choices=[(value, value) for value in ANNOTATION_COLORS]
    )
    version = models.PositiveIntegerField(default=1)  # optimistic lock
    deleted_at = models.DateTimeField(null=True, blank=True)  # soft delete only
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.pk)
