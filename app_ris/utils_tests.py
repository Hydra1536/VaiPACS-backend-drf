import re
from datetime import date
from unittest import mock

import pytest

from app_ris.models import AccessionCounter
from app_ris.test_utils import makePatient, makeStaff
from app_ris.utils import createOrder, generateAccessionNumber


@pytest.mark.django_db
class TestAccessionNumber:
    def test_accession_daily_sequence(self):
        day = date(2026, 3, 9)
        numbers = [generateAccessionNumber(day) for _ in range(3)]
        next_day = generateAccessionNumber(date(2026, 3, 10))
        # an earlier date keeps its own counter
        again = generateAccessionNumber(day)

        assert numbers == [
            "ACC-20260309-0001",
            "ACC-20260309-0002",
            "ACC-20260309-0003",
        ]
        assert next_day == "ACC-20260310-0001"
        assert again == "ACC-20260309-0004"
        assert AccessionCounter.objects.count() == 2

    def test_accession_default_is_today_and_clock_rollover(self):
        with mock.patch(
            "app_ris.utils.timezone.localdate", return_value=date(2026, 12, 31)
        ):
            last = generateAccessionNumber()
        with mock.patch(
            "app_ris.utils.timezone.localdate", return_value=date(2027, 1, 1)
        ):
            first = generateAccessionNumber()

        assert last == "ACC-20261231-0001"
        assert first == "ACC-20270101-0001"

    def test_accession_format(self):
        assert re.fullmatch(r"ACC-\d{8}-\d{4}", generateAccessionNumber())

    def test_accession_retry(self):
        # another request "created today's row first": the first lookup sees nothing,
        # the create hits the unique constraint, and the retry reads the real row
        day = date(2026, 3, 9)
        AccessionCounter.objects.create(date=day, last_value=5)
        real = AccessionCounter.objects.select_for_update
        calls = []

        def firstLookupSeesNothing():
            if not calls:
                calls.append(1)
                return AccessionCounter.objects.none()
            return real()

        with mock.patch.object(
            AccessionCounter.objects,
            "select_for_update",
            side_effect=firstLookupSeesNothing,
        ):
            number = generateAccessionNumber(day)

        assert number == "ACC-20260309-0006"
        assert AccessionCounter.objects.get(date=day).last_value == 6

    def test_create_order_numbers_are_unique(self):
        user, _ = makeStaff("Front desk")
        patient = makePatient(user)

        orders = [
            createOrder(
                patient=patient,
                priority="routine",
                clinical_indication="Synthetic",
                referring_physician="Dr. Test",
                created_by=user,
            )
            for _ in range(5)
        ]

        assert len({order.accession_number for order in orders}) == 5
