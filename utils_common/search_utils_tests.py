"""List-page search helpers: date parsing, choice matching and the Q shape."""

import pytest

from utils_common.search_utils import buildSearchQ, getMatchingChoices, parseSearchDate


@pytest.mark.parametrize(
    "term,expected",
    [
        ("04/03/1962", (1962, 3, 4)),  # day first: 4 March, not April 3
        ("04-03-1962", (1962, 3, 4)),
        ("04.03.1962", (1962, 3, 4)),
        ("1962-03-04", (1962, 3, 4)),
        ("1962/03/04", (1962, 3, 4)),
        ("4 Mar 1962", (1962, 3, 4)),
        ("04 Mar 1962", (1962, 3, 4)),
        ("4 March 1962", (1962, 3, 4)),
        ("4 mar 1962", (1962, 3, 4)),  # month name is case-insensitive
        ("Mar 1962", (1962, 3, None)),
        ("March 1962", (1962, 3, None)),
        ("1962", (1962, None, None)),
        ("4/3/1962", (1962, 3, 4)),  # no zero padding
        ("29/02/2024", (2024, 2, 29)),  # leap day
        ("31/12/1962", (1962, 12, 31)),
        ("  04/03/1962  ", (1962, 3, 4)),  # surrounding spaces
        ("4   Mar    1962", (1962, 3, 4)),  # inner runs of spaces collapse
        ("1900", (1900, None, None)),  # lower year bound
        ("2100", (2100, None, None)),  # upper year bound
    ],
)
def test_parse_search_date_formats(term, expected):
    assert parseSearchDate(term) == expected


def test_day_first_interpretation_is_not_month_first():
    assert parseSearchDate("04/03/1962") != (1962, 4, 3)
    assert parseSearchDate("12/01/2000") == (2000, 1, 12)


@pytest.mark.parametrize(
    "term",
    [
        "31/02/1962",  # no such day
        "29/02/2023",  # not a leap year
        "00/01/2000",
        "01/00/2000",
        "32/01/2000",
        "01/13/2000",
        "1899",  # below the year range
        "2101",
        "0000",
        "9999",
        "abc",
        "",
        "   ",
        "04/03",
        "04/03/62",  # two-digit year
        "Foo 1962",
        "1962-13-01",
        "1962-02-30",
        "12345",
        "19 62",
        "1e3",
        "04/03/1962 10:00",
        "04/03/1962'; DROP TABLE x;--",
    ],
)
def test_parse_search_date_rejects_non_dates(term):
    assert parseSearchDate(term) is None


class TestGetMatchingChoices:
    LABELS = {"active": "Active", "inactive": "Inactive"}

    def test_exact_label_beats_a_longer_label_containing_it(self):
        assert getMatchingChoices("active", self.LABELS) == ["active"]
        assert getMatchingChoices("INACTIVE", self.LABELS) == ["inactive"]

    def test_partial_word_matches_every_label_containing_it(self):
        assert sorted(getMatchingChoices("activ", self.LABELS)) == [
            "active",
            "inactive",
        ]

    def test_matches_the_value_as_well_as_the_label(self):
        labels = {"ready_for_read": "ready for read"}

        assert getMatchingChoices("ready_for", labels) == ["ready_for_read"]
        assert getMatchingChoices("for", labels) == ["ready_for_read"]

    def test_sex_style_exact_wins(self):
        labels = {"M": "Male", "F": "Female"}

        assert getMatchingChoices("male", labels) == ["M"]
        assert getMatchingChoices("fem", labels) == ["F"]
        assert getMatchingChoices("m", labels) == [
            "M"
        ]  # exact value M wins over Female

    def test_no_match_is_empty(self):
        assert getMatchingChoices("zzz", self.LABELS) == []

    def test_boolean_values_work(self):
        labels = {True: "Active", False: "Inactive"}

        assert getMatchingChoices("active", labels) == [True]
        assert getMatchingChoices("inactive", labels) == [False]

    @pytest.mark.parametrize("word", ["%", "_", "'", ";", "\\", ".*", "[a-z]"])
    def test_special_characters_are_plain_text(self, word):
        assert getMatchingChoices(word, self.LABELS) == []


class TestBuildSearchQ:
    def test_every_word_is_anded(self):
        query = buildSearchQ("smith john", text_fields=("last_name", "first_name"))

        assert query.connector == "AND" and len(query.children) == 2

    def test_a_whole_date_is_a_single_word(self):
        query = buildSearchQ("4 Mar 1962", text_fields=("name",), date_fields=("dob",))

        # one word: one text lookup for the whole "4 Mar 1962", not for "4", "Mar", "1962"
        assert str(query).count("icontains") == 1 and "dob__day" in str(query)

    def test_spaces_collapse_and_edges_are_trimmed(self):
        assert str(buildSearchQ("  a    b  ", text_fields=("name",))) == str(
            buildSearchQ("a b", text_fields=("name",))
        )

    def test_text_fields_use_icontains(self):
        query = buildSearchQ("x", text_fields=("name",))

        assert "name__icontains" in str(query)

    def test_date_word_adds_year_month_day_lookups(self):
        query = buildSearchQ("04/03/1962", text_fields=(), date_fields=("dob",))

        text = str(query)
        assert "dob__year" in text and "dob__month" in text and "dob__day" in text

    def test_year_only_adds_just_the_year(self):
        text = str(buildSearchQ("1962", text_fields=(), date_fields=("dob",)))

        assert "dob__year" in text and "dob__month" not in text

    def test_non_date_word_adds_no_date_lookup(self):
        text = str(buildSearchQ("abc", text_fields=("n",), date_fields=("dob",)))

        assert "dob__" not in text

    def test_choice_field_is_matched_by_label(self):
        query = buildSearchQ(
            "active", text_fields=(), choice_fields=(("on", {1: "Active"}),)
        )

        assert "on__in" in str(query)

    @pytest.mark.parametrize(
        "term", ["%", "_", "' OR '1'='1", "a;b", "\\", "\U0001f600"]
    )
    def test_special_characters_stay_inside_the_value(self, term):
        query = buildSearchQ(term, text_fields=("name",))

        # the term only ever appears as a value, never as extra lookups
        assert str(query).count("icontains") == len(term.split())
