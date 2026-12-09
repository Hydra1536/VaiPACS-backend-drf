"""requeueStuckInstances: only an overdue "processing" image is queued again.
The Celery task is mocked. Synthetic data only."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from app_imaging.enums import InstanceStatusEnum
from app_imaging.models import Instance
from app_imaging.tasks import STUCK_PROCESSING_MINUTES, requeueStuckInstances
from app_imaging.test_utils import getSeries, makeInstance, makeStudy
from app_ris.test_utils import makePatient, makeStaff

PROCESSING = InstanceStatusEnum.PROCESSING.value


@pytest.fixture
def process(monkeypatch):
    mocked = mock.MagicMock()
    monkeypatch.setattr("app_imaging.tasks.processInstance", mocked)
    return mocked


@pytest.fixture
def setup(db):
    user = makeStaff("Technologist")[0]
    study = makeStudy(makePatient(user), user)
    return getSeries(study), user


def age(instance, minutes):
    Instance.objects.filter(pk=instance.pk).update(
        updated_at=timezone.now() - timedelta(minutes=minutes)
    )


class TestRequeueStuckInstances:
    def test_overdue_processing_image_is_queued_once(self, process, setup):
        series, user = setup
        instance = makeInstance(series, user, status=PROCESSING)
        age(instance, STUCK_PROCESSING_MINUTES + 1)
        assert requeueStuckInstances() == 1
        process.delay.assert_called_once_with(str(instance.pk))
        assert requeueStuckInstances() == 0  # updated_at moved to now

    def test_recent_processing_image_is_left_alone(self, process, setup):
        series, user = setup
        makeInstance(series, user, status=PROCESSING)
        assert requeueStuckInstances() == 0
        process.delay.assert_not_called()

    @pytest.mark.parametrize("status", ["ready", "rejected"])
    def test_finished_image_is_left_alone(self, process, setup, status):
        series, user = setup
        instance = makeInstance(series, user, status=status)
        age(instance, STUCK_PROCESSING_MINUTES + 1)
        assert requeueStuckInstances() == 0
        process.delay.assert_not_called()

    def test_deleted_image_is_left_alone(self, process, setup):
        series, user = setup
        instance = makeInstance(series, user, status=PROCESSING)
        Instance.objects.filter(pk=instance.pk).update(
            deleted_at=timezone.now(),
            updated_at=timezone.now() - timedelta(minutes=STUCK_PROCESSING_MINUTES + 1),
        )
        assert requeueStuckInstances() == 0
