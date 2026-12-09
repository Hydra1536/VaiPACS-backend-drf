"""reset_demo_data: dev-only wipe of clinical rows and media. Synthetic data only."""

from datetime import date
from pathlib import Path

import pytest
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditLog
from app_audit.utils import recordAudit
from app_auth.models import User
from app_imaging.models import Instance, Series, Study
from app_imaging.test_utils import getSeries, makeInstance, makeStudy
from app_ris.models import Order, Patient
from app_ris.utils import createOrder


@pytest.fixture
def clinical(tech, patient, settings):
    """Two studies of one patient (the newer linked to the older), an image, an
    order through the real counters, a file under media/unmatched/ and one audit row."""
    user = tech[0]
    prior = makeStudy(patient, user, day=date(2026, 1, 2))
    current = makeStudy(patient, user, day=date(2026, 3, 4))
    Study.objects.filter(pk=current.pk).update(comparison_study=prior)
    makeInstance(getSeries(current), user)
    createOrder(
        patient=patient,
        priority="routine",
        clinical_indication="Synthetic indication",
        referring_physician="Dr. Test",
        created_by=user,
    )
    unmatched = Path(settings.MEDIA_ROOT) / "unmatched" / "x"
    unmatched.mkdir(parents=True)
    (unmatched / "a.dcm").write_bytes(b"synthetic")
    recordAudit(None, audit_actions.PATIENT_CREATE, category=AuditCategory.WRITE)
    return user


@pytest.mark.django_db
class TestResetDemoData:
    def test_refuses_without_debug(self, clinical, settings):
        settings.DEBUG = False
        settings.ALLOW_DEMO_SEED = True  # the demo-seed switch never unlocks a wipe

        with pytest.raises(CommandError):
            call_command("reset_demo_data", "--yes")

        assert Patient.objects.exists() and Instance.objects.exists()

    def test_refuses_without_yes(self, clinical, settings):
        settings.DEBUG = True

        with pytest.raises(CommandError):
            call_command("reset_demo_data")

        assert Patient.objects.exists() and Instance.objects.exists()

    def test_deletes_clinical_data_and_media_keeps_users_roles_and_audit(
        self, clinical, settings, django_capture_on_commit_callbacks
    ):
        settings.DEBUG = True
        users, groups = User.objects.count(), Group.objects.count()
        audit_ids = set(AuditLog.objects.values_list("id", flat=True))
        media = Path(settings.MEDIA_ROOT)
        assert (media / "studies").is_dir() and (media / "unmatched").is_dir()

        with django_capture_on_commit_callbacks(execute=True):
            call_command("reset_demo_data", "--yes")

        for model in (Patient, Order, Study, Series, Instance):
            assert not model.objects.exists(), model
        assert not (media / "studies").exists()
        assert not (media / "unmatched").exists()
        assert User.objects.count() == users and Group.objects.count() == groups
        assert audit_ids <= set(AuditLog.objects.values_list("id", flat=True))
        row = AuditLog.objects.get(action=audit_actions.DEMO_DATA_RESET)
        assert row.changes["patients"] == 1 and row.target_id == ""
        # the counters restart: the next order is RIS-000001 again
        order = createOrder(
            patient=Patient.objects.create(
                mrn="MRN-RESET-1",
                first_name="Test",
                last_name="Reset",
                birth_date=date(1980, 1, 1),
                sex="F",
                created_by=clinical,
            ),
            priority="routine",
            clinical_indication="Synthetic indication",
            referring_physician="Dr. Test",
            created_by=clinical,
        )
        assert order.ris_number == "RIS-000001"
