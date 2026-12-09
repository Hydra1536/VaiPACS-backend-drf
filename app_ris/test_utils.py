"""Helpers for the clinical (app_ris) and staff-account tests. Synthetic data only."""

import itertools
from datetime import datetime, time

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_ris.enums import OrderStatusEnum, PriorityEnum, SexEnum
from app_ris.models import Order, Patient
from utils_common.test_utils import assertPaginated

WORKLIST_COUNT_KEYS = {"stat", "urgent", "ready_to_read", "assigned_to_me", "final"}


def assertWorklistPage(resp, status_code=200):
    """A worklist page: paginated plus the quick-filter `counts`; returns results."""
    results = assertPaginated(resp, status_code, extra_keys=("counts",))
    assert set(resp.json()["counts"]) == WORKLIST_COUNT_KEYS
    return results


PHI_MARKER = "ZZPHIMARKER"
_sequence = itertools.count(1)


def makeStaff(role=None, email=None, **user_kwargs):
    """(user, client): an admin-type user in the seeded role (None = no role)."""
    call_command("seed_clinical_roles", verbosity=0)
    email = email or f"staff{next(_sequence)}@example.com"
    user = User.objects.create_user(
        email=email,
        username=email,
        password="testpass123",
        first_name="Staff",
        last_name="Member",
        user_type=UserTypeEnum.ADMIN.value,
        **user_kwargs,
    )
    if role:
        user.groups.add(Group.objects.get(name=role))
    client = APIClient()
    token = str(RefreshToken.for_user(user).access_token)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return user, client


def makePatient(created_by, **overrides):
    number = next(_sequence)
    fields = {
        "mrn": f"MRN{number:06d}",
        "first_name": "Test",
        "last_name": f"Patient{number}",
        "birth_date": "1980-05-17",
        "sex": SexEnum.FEMALE.value,
        "created_by": created_by,
    }
    fields.update(overrides)
    return Patient.objects.create(**fields)


def makeOrder(patient, created_by, day=None, **overrides):
    """A row inserted directly (no accession/RIS counter). day: local date of created_at."""
    number = next(_sequence)
    fields = {
        "patient": patient,
        "accession_number": f"ACC-TEST-{number:06d}",
        "ris_number": f"RIS-TEST-{number:06d}",
        "priority": PriorityEnum.ROUTINE.value,
        "clinical_indication": "Synthetic indication",
        "referring_physician": "Dr. Test",
        "status": OrderStatusEnum.SCHEDULED.value,
        "created_by": created_by,
    }
    fields.update(overrides)
    order = Order.objects.create(**fields)
    if day is not None:
        when = timezone.make_aware(datetime.combine(day, time(12, 0)))
        Order.objects.filter(pk=order.pk).update(created_at=when)
        order.refresh_from_db()
    return order
