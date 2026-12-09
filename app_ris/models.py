import uuid

from django.conf import settings
from django.db import models

from app_ris.enums import OrderStatusEnum, PriorityEnum, ProcedureEnum, SexEnum

# PHI: Patient (all identifying fields), Order.accession_number, Order.ris_number
# and Order.clinical_indication. __str__ never returns them (audit target_repr).


class Patient(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    mrn = models.CharField(max_length=32, unique=True)
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    birth_date = models.DateField()
    sex = models.CharField(
        max_length=1, choices=[(value, value) for value in SexEnum.getValues()]
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    deleted_at = models.DateTimeField(null=True, blank=True)  # soft delete only
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["last_name", "first_name"], name="ris_patient_name_idx"
            )
        ]

    def __str__(self):
        return str(self.pk)


class Order(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient = models.ForeignKey(
        Patient, on_delete=models.PROTECT, related_name="orders"
    )
    accession_number = models.CharField(max_length=20, unique=True)
    # "RIS-000123": global sequence (utils.generateRisNumber), never reused
    ris_number = models.CharField(max_length=20, unique=True)
    procedure = models.CharField(
        max_length=40,
        choices=[(value, value) for value in ProcedureEnum.getValues()],
        default=ProcedureEnum.MRI_BRAIN_STROKE.value,
    )
    priority = models.CharField(
        max_length=10, choices=[(value, value) for value in PriorityEnum.getValues()]
    )
    clinical_indication = models.TextField()  # max 1000, enforced by the serializer
    referring_physician = models.CharField(max_length=120)
    status = models.CharField(
        max_length=20,
        choices=[(value, value) for value in OrderStatusEnum.getValues()],
        default=OrderStatusEnum.SCHEDULED.value,
    )
    cancel_reason = models.CharField(max_length=200, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # the reading physician (a radiologist); the worklist's "Assigned to me"
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    version = models.PositiveIntegerField(default=1)  # optimistic lock
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("assign_order", "Can assign the reading physician"),
        ]
        indexes = [
            models.Index(
                fields=["status", "priority", "created_at"],
                name="ris_order_worklist_idx",
            )
        ]

    def __str__(self):
        return str(self.pk)  # accession number is PHI; keep it out of audit target_repr


class AccessionCounter(models.Model):
    """Last accession sequence used per local date (utils.generateAccessionNumber)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date = models.DateField(unique=True)
    last_value = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.date}: {self.last_value}"


class RisNumberCounter(models.Model):
    """Last RIS number used; one row, name "ris" (utils.generateRisNumber)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=20, unique=True)
    last_value = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name}: {self.last_value}"
