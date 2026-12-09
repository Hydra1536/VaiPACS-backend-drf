"""seed_all: one-run demo seed. Tiny stacks (--slices 1) and a per-test media dir
(app_imaging/conftest.py); the model cache dir is empty and the download is off with
APP_DEBUG off, so the synthetic phantom is used. Synthetic data only."""

import io

import pytest
from django.core.management import CommandError, call_command

from app_auth.models import User
from app_imaging.enums import InstanceStatusEnum
from app_imaging.management.commands.make_test_bundles import BUNDLE_ORDERS
from app_imaging.models import Instance
from app_ris.enums import OrderStatusEnum
from app_ris.models import Order, Patient

STRONG = "Zq7!rT9#mLw2xK"
STAFF_COUNT = 5
# 40 seed_demo patients + the reserved test-bundle ones (updated 2026-12-06)
PATIENT_COUNT = 40 + len(BUNDLE_ORDERS)


def runSeedAll(*args):
    out = io.StringIO()
    call_command("seed_all", *args, stdout=out, stderr=out)
    return out.getvalue()


def getCounts():
    return (
        User.objects.filter(email__endswith="@g.com").count(),
        Patient.objects.count(),
        Order.objects.count(),
        Instance.objects.count(),
    )


def bundleOrders():
    accessions = [row[-1] for row in BUNDLE_ORDERS]
    return Order.objects.filter(
        accession_number__in=accessions, status=OrderStatusEnum.SCHEDULED.value
    )


@pytest.fixture
def prod(settings, tmp_path):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = True
    settings.DEMO_SEED_PASSWORD = ""
    settings.DEMO_MODEL_CACHE_DIR = str(tmp_path / "model-cache")


@pytest.mark.django_db
class TestSeedAllOptions:
    @pytest.mark.parametrize("slices", ["0", "65", "-1"])
    def test_slices_out_of_range_fail_before_any_write(self, settings, slices):
        settings.DEBUG = True

        with pytest.raises(CommandError, match="1-64"):
            runSeedAll("--slices", slices)

        assert getCounts() == (0, 0, 0, 0)
        assert not User.objects.exists()

    def test_refuses_with_debug_and_allow_off(self, settings):
        settings.DEBUG = False
        settings.ALLOW_DEMO_SEED = False

        with pytest.raises(CommandError, match="seed_all"):
            runSeedAll("--password", STRONG)

        assert getCounts() == (0, 0, 0, 0)

    def test_no_studies_creates_staff_patients_and_orders_but_no_images(self, settings):
        settings.DEBUG = True

        output = runSeedAll("--no-studies", "--no-reading")

        users, patients, orders, instances = getCounts()
        assert users == STAFF_COUNT and patients == PATIENT_COUNT and orders > 0
        assert instances == 0
        assert "Vaipacs@123" in output  # dev default shown in dev only
        assert bundleOrders().count() == len(BUNDLE_ORDERS)  # (updated 2026-12-06)

    def test_prod_mode_without_a_password_is_refused_and_writes_nothing(self, prod):
        with pytest.raises(CommandError, match="DEMO_SEED_PASSWORD"):
            runSeedAll("--no-studies")

        assert getCounts() == (0, 0, 0, 0)


@pytest.mark.django_db
def test_prod_mode_runs_everything_in_process_and_twice_gives_the_same_counts(prod):
    first_output = runSeedAll("--slices", "1", "--password", STRONG)

    first = getCounts()
    users, patients, orders, instances = first
    assert (
        users == STAFF_COUNT
        and patients == PATIENT_COUNT
        and orders > 0
        and instances > 0
    )
    # no Celery worker: processing ran eagerly in the command, nothing left queued
    statuses = set(Instance.objects.values_list("status", flat=True))
    assert InstanceStatusEnum.READY.value in statuses
    assert InstanceStatusEnum.PROCESSING.value not in statuses
    assert STRONG not in first_output and "password not shown" in first_output
    # (updated 2026-12-06) the reserved test-bundle orders exist and stay image-free
    assert bundleOrders().count() == len(BUNDLE_ORDERS)
    assert not Instance.objects.filter(study__order__in=bundleOrders()).exists()

    second_output = runSeedAll("--slices", "1", "--password", STRONG)

    assert getCounts() == first
    assert STRONG not in second_output
