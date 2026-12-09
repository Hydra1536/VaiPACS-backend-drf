"""ageBand: the only way an age leaves VaiPacs (owner rule: no part of the DOB does)."""

import re
from datetime import date

import pytest

from app_exchange.utils import ageBand


@pytest.mark.parametrize(
    "birth, on, expected",
    [
        # birthday today / the day before / the day after
        (date(1980, 5, 17), date(2026, 5, 17), "Age 46"),
        (date(1980, 5, 17), date(2026, 5, 16), "Age 45"),
        (date(1980, 5, 17), date(2026, 5, 18), "Age 46"),
        # month boundary: same day, earlier month
        (date(1980, 5, 17), date(2026, 4, 30), "Age 45"),
        # newborn and same-day exam
        (date(2026, 3, 1), date(2026, 3, 1), "Age 0"),
        (date(2025, 12, 31), date(2026, 3, 1), "Age 0"),
        (date(2025, 3, 1), date(2026, 3, 1), "Age 1"),
        # the top-code boundary (HIPAA: 90 and over are aggregated)
        (date(1937, 5, 17), date(2026, 5, 17), "Age 89"),
        (
            date(1936, 5, 18),
            date(2026, 5, 17),
            "Age 89",
        ),  # day before the 90th birthday
        (date(1936, 5, 17), date(2026, 5, 17), "Age 90+"),
        (date(1921, 1, 1), date(2026, 5, 17), "Age 90+"),  # 105
        (date(1800, 1, 1), date(2026, 5, 17), "Age 90+"),
        # 29 Feb birth: before / on 1 Mar of a non-leap year, and in a leap year
        (date(2000, 2, 29), date(2025, 2, 28), "Age 24"),
        (date(2000, 2, 29), date(2025, 3, 1), "Age 25"),
        (date(2000, 2, 29), date(2028, 2, 28), "Age 27"),
        (date(2000, 2, 29), date(2028, 2, 29), "Age 28"),
        # a birth date after the exam date never gives a negative age
        (date(2026, 6, 1), date(2026, 3, 1), "Age 0"),
    ],
)
def test_age_band(birth, on, expected):
    assert ageBand(birth, on) == expected


@pytest.mark.parametrize(
    "birth", [date(1943, 5, 17), date(1930, 2, 3), date(2026, 1, 1)]
)
def test_result_carries_no_birth_data(birth):
    result = ageBand(birth, date(2026, 3, 1))

    assert re.fullmatch(r"Age (\d{1,2}|90\+)", result)
    assert birth.isoformat() not in result


def test_older_than_89_all_collapse_to_one_value():
    results = {ageBand(date(1926 - n, 1, 1), date(2026, 5, 17)) for n in range(0, 40)}

    assert results == {"Age 90+"}
