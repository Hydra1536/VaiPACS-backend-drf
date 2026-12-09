"""seed_demo assigns the reading physicians once (phase 7). Synthetic data only."""

import pytest
from django.core.management import call_command
from django.test import override_settings

from app_auth.models import User
from app_ris.models import Order


@pytest.mark.django_db
class TestSeedDemoReaders:
    # override_settings can't decorate a plain pytest class, so each test carries it (updated 2026-12-05)
    # BT7.90
    @override_settings(DEBUG=True)
    def test_readers_are_assigned_and_only_radiologists(self):
        call_command("seed_demo", verbosity=0)

        assigned = Order.objects.filter(assigned_to__isnull=False)
        assert assigned.exists()
        assert set(assigned.values_list("assigned_to__email", flat=True)) <= {
            "rad@g.com",
            "rad1@g.com",
        }
        assert not assigned.filter(patient__deleted_at__isnull=False).exists()

    # BT7.91
    @override_settings(DEBUG=True)
    def test_second_run_keeps_assignments_and_versions(self):
        call_command("seed_demo", verbosity=0)
        before = dict(Order.objects.values_list("pk", "assigned_to_id"))
        versions = dict(Order.objects.values_list("pk", "version"))
        # an assignment changed in the UI must stay
        picked = Order.objects.filter(assigned_to__isnull=False).first()
        Order.objects.filter(pk=picked.pk).update(
            assigned_to=User.objects.get(email="rad1@g.com")
            if picked.assigned_to.email == "rad@g.com"
            else User.objects.get(email="rad@g.com")
        )
        changed = Order.objects.get(pk=picked.pk).assigned_to_id

        call_command("seed_demo", verbosity=0)

        after = dict(Order.objects.values_list("pk", "assigned_to_id"))
        assert after[picked.pk] == changed != before[picked.pk]
        assert {k: v for k, v in after.items() if k != picked.pk} == {
            k: v for k, v in before.items() if k != picked.pk
        }
        assert dict(Order.objects.values_list("pk", "version")) == versions
