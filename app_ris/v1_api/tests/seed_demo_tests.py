import re
from datetime import date

import pytest
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.test import override_settings
from django.utils import timezone

from app_auth.models import User
from app_ris.models import Order, Patient

EXPECTED_STAFF = {
    "admin@g.com": "Admin",
    "desk@g.com": "Front desk",
    "tech@g.com": "Technologist",
    "rad@g.com": "Radiologist",
    "rad1@g.com": "Radiologist",
}


def getAge(birth_date, today):
    return (
        today.year
        - birth_date.year
        - ((today.month, today.day) < (birth_date.month, birth_date.day))
    )


def getCounts():
    return (
        Patient.objects.count(),
        Order.objects.count(),
        User.objects.count(),
        Group.objects.count(),
    )


@pytest.mark.django_db
class TestSeedDemo:
    def test_refuses_when_debug_off(self):
        with override_settings(DEBUG=False, ALLOW_DEMO_SEED=False):
            with pytest.raises(CommandError):
                call_command("seed_demo", verbosity=0)

        assert Patient.objects.count() == 0
        assert not User.objects.filter(email__in=EXPECTED_STAFF).exists()

    @override_settings(DEBUG=True)
    def test_seed_creates_staff(self):
        call_command("seed_demo", verbosity=0)

        for email, role in EXPECTED_STAFF.items():
            user = User.objects.get(email=email)
            assert user.user_type == "admin"
            assert user.check_password("Vaipacs@123")
            assert [group.name for group in user.groups.all()] == [role]
            assert not user.is_superuser

    @override_settings(DEBUG=True)
    def test_seed_creates_patients_and_orders(self):
        call_command("seed_demo", verbosity=0)

        today = timezone.localdate()
        assert Patient.objects.count() == 40
        assert Order.objects.count() > 0
        for order in Order.objects.all():
            match = re.fullmatch(
                r"ACC-(\d{4})(\d{2})(\d{2})-\d{4}", order.accession_number
            )
            assert match, order.accession_number
            date(*map(int, match.groups()))  # a real calendar date
        cancelled = Order.objects.filter(status="cancelled")
        assert cancelled.count() == 3
        assert all(order.cancel_reason for order in cancelled)
        assert any(
            getAge(patient.birth_date, today) >= 90 for patient in Patient.objects.all()
        )
        assert all(patient.birth_date <= today for patient in Patient.objects.all())

    @override_settings(DEBUG=True)
    def test_seed_twice_creates_no_duplicates(self):
        call_command("seed_demo", verbosity=0)
        counts = getCounts()

        call_command("seed_demo", verbosity=0)

        assert getCounts() == counts
        for email in EXPECTED_STAFF:
            assert User.objects.get(email=email).groups.count() == 1
