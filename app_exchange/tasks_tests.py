"""requeueStuckDispatches: only an overdue pending message is queued again.
The Celery sender is mocked. Synthetic data only."""

import itertools
from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from app_exchange.models import Dispatch, Hl7Message
from app_exchange.tasks import STUCK_PENDING_MINUTES, requeueStuckDispatches
from app_imaging.test_utils import makeStudy
from app_ris.test_utils import makePatient, makeStaff

_counter = itertools.count(1)


@pytest.fixture
def sender(monkeypatch):
    mocked = mock.MagicMock()
    monkeypatch.setattr("app_exchange.tasks.sendHl7Message", mocked)
    return mocked


@pytest.fixture
def user(db):
    return makeStaff("Radiologist")[0]


@pytest.fixture
def study(user):
    return makeStudy(makePatient(user), user, tagged=False)


@pytest.fixture
def make_message(user, study):
    def make(status="pending", next_attempt=None, updated=None):
        number = next(_counter)
        dispatch = Dispatch.objects.create(
            study=study,
            report_version=number,
            result_status="F",
            created_by=user,
            idempotency_key=f"{number:064d}",
            attested_at=timezone.now(),
            image_count=1,
        )
        message = Hl7Message.objects.create(
            dispatch=dispatch,
            control_id=f"VP-T{number:07d}",
            body="MSH|synthetic",
            status=status,
            next_attempt_at=next_attempt,
        )
        if updated is not None:
            Hl7Message.objects.filter(pk=message.pk).update(updated_at=updated)
        return message

    return make


def ago(minutes):
    return timezone.now() - timedelta(minutes=minutes)


@pytest.mark.django_db
class TestRequeueStuckDispatches:
    # BT6.320
    def test_overdue_pending_is_queued_and_moved_to_now(self, sender, make_message):
        stuck = make_message(next_attempt=ago(STUCK_PENDING_MINUTES + 5))

        assert requeueStuckDispatches() == 1

        sender.delay.assert_called_once_with(str(stuck.pk))
        stuck.refresh_from_db()
        assert stuck.status == "pending"
        assert stuck.next_attempt_at > ago(1)

    # BT6.321
    def test_recent_pending_is_left_alone(self, sender, make_message):
        make_message(next_attempt=ago(1))
        make_message(next_attempt=timezone.now() + timedelta(minutes=30))  # backoff

        assert requeueStuckDispatches() == 0
        sender.delay.assert_not_called()

    # BT6.322
    @pytest.mark.parametrize("status", ["sent", "acked", "failed"])
    def test_only_pending_is_requeued(self, sender, make_message, status):
        make_message(status=status, next_attempt=ago(60))

        assert requeueStuckDispatches() == 0
        sender.delay.assert_not_called()

    # BT6.323
    def test_pending_without_next_attempt_uses_updated_at(self, sender, make_message):
        old = make_message(next_attempt=None, updated=ago(60))
        fresh = make_message(next_attempt=None)

        assert requeueStuckDispatches() == 1

        sender.delay.assert_called_once_with(str(old.pk))
        assert fresh.pk != old.pk

    # BT6.324
    def test_boundary_just_inside_and_just_outside_the_cutoff(
        self, sender, make_message
    ):
        inside = make_message(next_attempt=ago(STUCK_PENDING_MINUTES - 1))
        outside = make_message(next_attempt=ago(STUCK_PENDING_MINUTES + 1))

        assert requeueStuckDispatches() == 1

        sender.delay.assert_called_once_with(str(outside.pk))
        assert inside.pk != outside.pk

    # BT6.325
    def test_a_second_run_does_not_queue_the_same_message_again(
        self, sender, make_message
    ):
        make_message(next_attempt=ago(60))

        assert requeueStuckDispatches() == 1
        assert requeueStuckDispatches() == 0

        assert sender.delay.call_count == 1

    # BT6.326
    def test_mixed_batch_queues_only_the_stuck_ones(self, sender, make_message):
        stuck = [make_message(next_attempt=ago(30)), make_message(next_attempt=ago(20))]
        make_message(next_attempt=ago(1))
        make_message(status="acked", next_attempt=ago(90))

        assert requeueStuckDispatches() == 2

        queued = {call.args[0] for call in sender.delay.call_args_list}
        assert queued == {str(message.pk) for message in stuck}

    # BT6.327
    def test_nothing_to_do_returns_zero_without_error(self, sender, db):
        assert requeueStuckDispatches() == 0
        sender.delay.assert_not_called()

    # BT6.328
    def test_the_task_does_not_touch_the_message_body_or_control_id(
        self, sender, make_message
    ):
        message = make_message(next_attempt=ago(60))

        requeueStuckDispatches()

        message.refresh_from_db()
        assert message.body == "MSH|synthetic" and message.attempts == 0
        assert message.control_id.startswith("VP-T")
