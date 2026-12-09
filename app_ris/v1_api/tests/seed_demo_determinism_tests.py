"""seed_demo.getOrderTimes uses the same random stream whatever the time of day."""

import random
from datetime import datetime

import pytest
from django.utils import timezone

from app_ris.management.commands import seed_demo
from app_ris.management.commands.seed_demo import TODAY_ORDER_COUNT, Command


def runAt(monkeypatch, hour, minute):
    now = timezone.make_aware(datetime(2026, 6, 15, hour, minute))
    monkeypatch.setattr(timezone, "localtime", lambda *a, **k: now)
    rng = random.Random(seed_demo.SEED)
    times = Command().getOrderTimes(rng)
    return now, times, rng.random()


def test_the_random_stream_does_not_depend_on_the_time_of_day(monkeypatch):
    _, _, early_next = runAt(monkeypatch, 0, 30)
    _, _, late_next = runAt(monkeypatch, 23, 30)

    assert early_next == late_next


@pytest.mark.parametrize("hour,minute", [(0, 30), (12, 0), (23, 30)])
def test_today_orders_fall_within_the_elapsed_minutes(monkeypatch, hour, minute):
    now, times, _ = runAt(monkeypatch, hour, minute)

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = [t for t in times if t.date() == now.date()]
    assert len(times) == seed_demo.ORDER_COUNT
    assert len(today) == TODAY_ORDER_COUNT
    assert all(today_start <= t <= now for t in today)
