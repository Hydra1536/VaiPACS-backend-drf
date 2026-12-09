"""seed_demo outside dev (APP_DEBUG off + ALLOW_DEMO_SEED): the staff password rules,
re-run behaviour and the MRN collision guard. Synthetic data only."""

import io
import random

import pytest
from django.core.management import CommandError, call_command

from app_auth.models import User
from app_ris.management.commands.seed_demo import SEED, STAFF, getDemoMrns
from app_ris.models import Order, Patient
from app_ris.test_utils import makePatient, makeStaff

STAFF_EMAILS = [row[0] for row in STAFF]
STRONG = "Zq7!rT9#mLw2xK"
CHANGED = "Another!Pw8vN3"


@pytest.fixture
def prod(settings):
    settings.DEBUG = False
    settings.ALLOW_DEMO_SEED = True
    settings.DEMO_SEED_PASSWORD = ""


def runSeed(*args):
    out, err = io.StringIO(), io.StringIO()
    call_command("seed_demo", *args, stdout=out, stderr=err)
    return out.getvalue() + err.getvalue()


def staffCount():
    return User.objects.filter(email__in=STAFF_EMAILS).count()


@pytest.mark.django_db
class TestSeedDemoStaffPassword:
    def test_missing_password_is_refused_and_nothing_is_created(self, prod):
        with pytest.raises(CommandError, match="DEMO_SEED_PASSWORD"):
            runSeed()

        assert staffCount() == 0
        assert not Patient.objects.exists()

    def test_the_dev_default_is_refused_with_debug_off(self, prod):
        with pytest.raises(CommandError, match="dev default"):
            runSeed("--password", "Vaipacs@123")

        assert staffCount() == 0

    @pytest.mark.parametrize("weak", ["12345678", "Ab1!xyz"])
    def test_weak_password_is_rejected(self, prod, weak):
        with pytest.raises(CommandError, match="rejected"):
            runSeed("--password", weak)

        assert staffCount() == 0
        assert not Patient.objects.exists()

    def test_strong_password_creates_staff_who_can_authenticate_and_is_not_printed(
        self, prod, capsys
    ):
        output = runSeed("--password", STRONG)

        assert staffCount() == 5
        for email in STAFF_EMAILS:
            assert User.objects.get(email=email).check_password(STRONG)
        captured = capsys.readouterr()
        for text in (output, captured.out, captured.err):
            assert STRONG not in text
        assert "not shown" in output and "Vaipacs@123" not in output

    def test_demo_seed_password_setting_is_used(self, prod, settings):
        settings.DEMO_SEED_PASSWORD = STRONG

        output = runSeed()

        assert User.objects.get(email="desk@g.com").check_password(STRONG)
        assert STRONG not in output

    def test_rerun_keeps_a_changed_password_and_reset_passwords_overrides_it(
        self, prod
    ):
        runSeed("--password", STRONG)
        desk = User.objects.get(email="desk@g.com")
        desk.set_password(CHANGED)
        desk.save()

        runSeed()  # nothing to set: no password needed either

        assert User.objects.get(email="desk@g.com").check_password(CHANGED)
        runSeed("--password", STRONG, "--reset-passwords")
        desk = User.objects.get(email="desk@g.com")
        assert desk.check_password(STRONG) and not desk.check_password(CHANGED)

    def test_rerun_after_a_missing_account_asks_for_a_password_again(self, prod):
        runSeed("--password", STRONG)
        User.objects.filter(email="tech@g.com").delete()

        with pytest.raises(CommandError, match="DEMO_SEED_PASSWORD"):
            runSeed()

    def test_debug_on_uses_the_dev_default_and_ignores_demo_seed_password(
        self, settings
    ):
        settings.DEBUG = True
        settings.ALLOW_DEMO_SEED = False
        settings.DEMO_SEED_PASSWORD = STRONG

        runSeed()

        for email in STAFF_EMAILS:
            user = User.objects.get(email=email)
            assert user.check_password("Vaipacs@123")
            assert not user.check_password(STRONG)


@pytest.mark.django_db
class TestSeedDemoMrnCollision:
    def test_a_demo_mrn_of_a_foreign_patient_stops_the_seed_and_rolls_back(self, prod):
        other, _ = makeStaff("Front desk")
        mrn = getDemoMrns(random.Random(SEED))[0]
        makePatient(other, mrn=mrn)
        users_before = User.objects.count()

        with pytest.raises(CommandError, match="did not create"):
            runSeed("--password", STRONG)

        assert staffCount() == 0
        assert User.objects.count() == users_before
        assert list(Patient.objects.values_list("mrn", flat=True)) == [mrn]
        assert not Order.objects.exists()
