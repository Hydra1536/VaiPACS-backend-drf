"""RIS number (RIS-000123): one global sequence, never reused, backfill, payloads, PHI."""

import importlib
import logging
import re
from datetime import date

import pytest
from django.apps import apps as django_apps
from django.db import IntegrityError, transaction
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from app_audit.test_utils import assertNoSecretInAudit
from app_ris.models import AccessionCounter, Order, RisNumberCounter
from app_ris.signals import order_created
from app_ris.test_utils import assertWorklistPage, makeOrder, makePatient, makeStaff
from app_ris.utils import (
    RIS_COUNTER_NAME,
    createOrder,
    generateAccessionNumber,
    generateRisNumber,
    takeNextCounterValue,
)
from utils_common.test_utils import assertSuccess

RIS_RE = re.compile(r"^RIS-\d{6}$")
backfill_module = importlib.import_module("app_ris.migrations.0002_order_ris_number")


@pytest.fixture
def desk(db):
    return makeStaff("Front desk")


@pytest.fixture
def patient(desk):
    return makePatient(desk[0])


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


def newOrder(patient, user, **kwargs):
    return createOrder(
        patient=patient,
        priority="routine",
        clinical_indication="Synthetic indication",
        referring_physician="Dr. Test",
        created_by=user,
        **kwargs,
    )


def orderBody(patient, **overrides):
    body = {
        "patient_id": str(patient.pk),
        "priority": "routine",
        "clinical_indication": "Synthetic indication",
        "referring_physician": "Dr. Test",
    }
    body.update(overrides)
    return body


@pytest.mark.django_db
class TestRisSequence:
    def test_first_numbers_are_000001_and_up(self, desk, patient):
        numbers = [newOrder(patient, desk[0]).ris_number for _ in range(3)]

        assert numbers == ["RIS-000001", "RIS-000002", "RIS-000003"]

    def test_counter_row_is_single_and_tracks_the_last_value(self, desk, patient):
        for _ in range(3):
            newOrder(patient, desk[0])

        counter = RisNumberCounter.objects.get()
        assert (counter.name, counter.last_value) == (RIS_COUNTER_NAME, 3)

    def test_sequence_is_global_across_days_while_accession_restarts(
        self, desk, patient
    ):
        first = newOrder(patient, desk[0], on_date=date(2026, 3, 1))
        second = newOrder(patient, desk[0], on_date=date(2026, 3, 2))
        third = newOrder(patient, desk[0], on_date=date(2026, 3, 2))

        assert [o.ris_number for o in (first, second, third)] == [
            "RIS-000001",
            "RIS-000002",
            "RIS-000003",
        ]
        assert [o.accession_number for o in (first, second, third)] == [
            "ACC-20260301-0001",
            "ACC-20260302-0001",
            "ACC-20260302-0002",
        ]

    def test_ris_and_accession_counters_are_independent(self):
        generateAccessionNumber(date(2026, 3, 1))
        generateAccessionNumber(date(2026, 3, 1))

        assert generateRisNumber() == "RIS-000001"
        assert AccessionCounter.objects.get().last_value == 2

    @pytest.mark.parametrize(
        "last_value, expected",
        [
            (0, "RIS-000001"),
            (999_998, "RIS-999999"),  # last 6-digit number
            (999_999, "RIS-1000000"),  # grows wider, never wraps or truncates
        ],
    )
    def test_padding_boundaries(self, last_value, expected):
        # migration 0002 already created the counter row: set it, don't add a second
        RisNumberCounter.objects.update_or_create(
            name=RIS_COUNTER_NAME, defaults={"last_value": last_value}
        )

        assert generateRisNumber() == expected

    def test_numbers_are_unique_over_many_orders(self, desk, patient):
        numbers = [newOrder(patient, desk[0]).ris_number for _ in range(25)]

        assert len(set(numbers)) == 25 and all(RIS_RE.match(n) for n in numbers)
        assert numbers == sorted(numbers)  # monotonic (same width)

    def test_database_rejects_a_duplicate_ris_number(self, desk, patient):
        newOrder(patient, desk[0])

        with pytest.raises(IntegrityError), transaction.atomic():
            makeOrder(patient, desk[0], ris_number="RIS-000001")

        assert Order.objects.count() == 1

    def test_a_cancelled_orders_number_is_never_reused(self, desk, patient):
        user, client = desk
        first = assertSuccess(
            client.post(
                reverse("app_ris:v1:admin-order-create"),
                orderBody(patient),
                format="json",
            ),
            201,
        )
        cancel = client.post(
            reverse("app_ris:v1:admin-order-cancel", kwargs={"pk": first["id"]}),
            {"reason": "Synthetic reason", "version": first["version"]},
            format="json",
        )
        assert cancel.status_code == 200, cancel.content

        second = newOrder(patient, user)

        assert first["ris_number"] == "RIS-000001"
        assert second.ris_number == "RIS-000002"
        assert Order.objects.get(pk=first["id"]).ris_number == "RIS-000001"

    def test_failed_order_create_rolls_the_counter_back_too(self, desk, patient):
        def boom(sender, **kwargs):
            raise RuntimeError("receiver failed")

        order_created.connect(boom, weak=False)
        try:
            with pytest.raises(RuntimeError):
                newOrder(patient, desk[0])
        finally:
            order_created.disconnect(boom)

        assert not Order.objects.exists()
        # no gap in the sequence: the row seeded by migration 0002 is still at 0
        assert not RisNumberCounter.objects.filter(last_value__gt=0).exists()
        assert newOrder(patient, desk[0]).ris_number == "RIS-000001"

    def test_lost_create_race_falls_back_to_the_existing_row(self):
        """Another request created the counter row between our lookup and create:
        the IntegrityError path must reuse it and still bump it by one.
        Proves the fallback path only, not the row lock: SQLite ignores
        select_for_update, so locking is covered only on Postgres."""
        RisNumberCounter.objects.update_or_create(
            name=RIS_COUNTER_NAME, defaults={"last_value": 5}
        )

        class RacyQuerySet:
            def __init__(self, owner, queryset):
                self.owner, self.queryset = owner, queryset

            def filter(self, **lookup):
                return RacyQuerySet(self.owner, self.queryset.filter(**lookup))

            def first(self):
                if self.owner.blind:  # the row exists but this lookup missed it
                    self.owner.blind = False
                    return None
                return self.queryset.first()

            def get(self, **lookup):
                return self.queryset.get(**lookup)

        class RacyModel:
            blind = True

            @property
            def objects(self):
                return self

            def select_for_update(self):
                return RacyQuerySet(self, RisNumberCounter.objects.select_for_update())

            def create(self, **lookup):
                return RisNumberCounter.objects.create(**lookup)

        value = takeNextCounterValue(RacyModel(), name=RIS_COUNTER_NAME)

        assert value == 6
        assert RisNumberCounter.objects.get().last_value == 6

    def test_replayed_create_request_without_key_makes_a_new_number(
        self, desk, patient
    ):
        _, client = desk
        url = reverse("app_ris:v1:admin-order-create")

        one = assertSuccess(client.post(url, orderBody(patient), format="json"), 201)
        two = assertSuccess(client.post(url, orderBody(patient), format="json"), 201)

        assert (one["ris_number"], two["ris_number"]) == ("RIS-000001", "RIS-000002")

    def test_idempotent_replay_returns_the_same_ris_number(self, desk, patient):
        _, client = desk
        url = reverse("app_ris:v1:admin-order-create")
        headers = {"HTTP_IDEMPOTENCY_KEY": "synthetic-key-1"}

        one = assertSuccess(
            client.post(url, orderBody(patient), format="json", **headers), 201
        )
        two = assertSuccess(
            client.post(url, orderBody(patient), format="json", **headers), 200
        )

        assert one["ris_number"] == two["ris_number"] == "RIS-000001"
        assert RisNumberCounter.objects.get().last_value == 1


@pytest.mark.django_db
class TestBackfillMigration:
    """0002_order_ris_number.backfillRisNumbers, run on real rows."""

    def run(self):
        backfill_module.backfillRisNumbers(django_apps, None)

    def test_existing_orders_are_numbered_oldest_first_and_counter_continues(
        self, desk, patient
    ):
        user, _ = desk
        newest = makeOrder(patient, user, day=date(2026, 3, 3))
        oldest = makeOrder(patient, user, day=date(2026, 3, 1))
        middle = makeOrder(patient, user, day=date(2026, 3, 2))

        self.run()

        for order, expected in ((oldest, 1), (middle, 2), (newest, 3)):
            order.refresh_from_db()
            assert order.ris_number == f"RIS-{expected:06d}"
        assert RisNumberCounter.objects.get(name=RIS_COUNTER_NAME).last_value == 3
        assert generateRisNumber() == "RIS-000004"

    def test_no_orders_leaves_the_counter_at_zero(self):
        self.run()

        assert RisNumberCounter.objects.get(name=RIS_COUNTER_NAME).last_value == 0
        assert generateRisNumber() == "RIS-000001"

    def test_running_twice_gives_the_same_numbers(self, desk, patient):
        user, _ = desk
        first = makeOrder(patient, user, day=date(2026, 3, 1))
        second = makeOrder(patient, user, day=date(2026, 3, 2))

        self.run()
        self.run()

        first.refresh_from_db(), second.refresh_from_db()
        assert (first.ris_number, second.ris_number) == ("RIS-000001", "RIS-000002")
        assert RisNumberCounter.objects.count() == 1

    def test_backfill_counter_name_matches_the_live_constant(self):
        assert backfill_module.RIS_COUNTER_NAME == RIS_COUNTER_NAME


@pytest.mark.django_db
class TestRisNumberInPayloads:
    def test_create_and_detail_carry_the_number(self, desk, patient):
        _, client = desk

        created = assertSuccess(
            client.post(
                reverse("app_ris:v1:admin-order-create"),
                orderBody(patient),
                format="json",
            ),
            201,
        )
        detail = assertSuccess(
            client.get(
                reverse("app_ris:v1:admin-order-detail", kwargs={"pk": created["id"]})
            )
        )

        assert created["ris_number"] == detail["ris_number"] == "RIS-000001"
        assert Order.objects.get().ris_number == "RIS-000001"

    def test_mass_assigned_ris_number_is_ignored(self, desk, patient):
        _, client = desk

        data = assertSuccess(
            client.post(
                reverse("app_ris:v1:admin-order-create"),
                orderBody(patient, ris_number="RIS-999999", id="x"),
                format="json",
            ),
            201,
        )

        assert data["ris_number"] == "RIS-000001"

    def test_worklist_rows_and_study_overview_carry_the_number(self, desk, patient):
        user, client = desk
        order = newOrder(patient, user)
        study = order.study

        rows = assertWorklistPage(client.get(reverse("app_ris:v1:admin-worklist")))
        _, tech = makeStaff("Technologist")
        overview = assertSuccess(
            tech.get(
                reverse("app_imaging:v1:admin-study-detail", kwargs={"pk": study.pk})
            )
        )

        assert rows[0]["ris_number"] == "RIS-000001"
        assert overview["ris_number"] == "RIS-000001"

    @pytest.mark.parametrize(
        "term, expected",
        [
            ("RIS-000002", [2]),  # whole number
            ("ris-000002", [2]),  # case-insensitive
            ("000003", [3]),  # numeric part
            ("00001", [1]),  # part inside the number
            ("RIS-00000", [1, 2, 3]),  # shared prefix finds all
            ("RIS-000099", []),
        ],
    )
    def test_worklist_search_finds_by_ris_number(self, desk, patient, term, expected):
        user, client = desk
        orders = {n: newOrder(patient, user) for n in (1, 2, 3)}

        rows = assertWorklistPage(
            client.get(reverse("app_ris:v1:admin-worklist"), {"q": term})
        )

        assert {r["id"] for r in rows} == {str(orders[n].pk) for n in expected}


@pytest.mark.django_db
class TestRisNumberPhi:
    def test_number_never_reaches_audit_rows_or_logs(self, desk, patient, caplog):
        user, client = desk
        with caplog.at_level(logging.DEBUG):
            created = assertSuccess(
                client.post(
                    reverse("app_ris:v1:admin-order-create"),
                    orderBody(patient),
                    format="json",
                ),
                201,
            )
            url = reverse("app_ris:v1:admin-order-detail", kwargs={"pk": created["id"]})
            client.get(url)
            client.get(reverse("app_ris:v1:admin-worklist"), {"q": "RIS-000001"})
            client.post(
                reverse("app_ris:v1:admin-order-cancel", kwargs={"pk": created["id"]}),
                {"reason": "Synthetic reason", "version": 1},
                format="json",
            )

        assert created["ris_number"] == "RIS-000001"
        assertNoSecretInAudit("RIS-000001", "000001")
        assert "RIS-000001" not in caplog.text

    def test_order_str_is_not_the_ris_number(self, desk, patient):
        order = newOrder(patient, desk[0])

        assert order.ris_number not in str(order)


@pytest.mark.django_db
class TestSeedDemoRisNumbers:
    @override_settings(DEBUG=True)
    def test_every_seeded_order_has_a_unique_sequential_number(self):
        call_command("seed_demo", verbosity=0)

        count = Order.objects.count()
        numbers = set(Order.objects.values_list("ris_number", flat=True))
        assert count > 0
        assert numbers == {f"RIS-{n:06d}" for n in range(1, count + 1)}
        assert RisNumberCounter.objects.get().last_value == count

    @override_settings(DEBUG=True)
    def test_seeding_twice_keeps_numbers_unique(self):
        call_command("seed_demo", verbosity=0)
        before = Order.objects.count()
        call_command("seed_demo", verbosity=0)

        numbers = list(Order.objects.values_list("ris_number", flat=True))
        assert len(numbers) == len(set(numbers))
        assert RisNumberCounter.objects.get().last_value == Order.objects.count()
        assert Order.objects.count() >= before
