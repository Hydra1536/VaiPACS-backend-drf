"""List-page search: every word of the search box must match some column."""

import re
from datetime import datetime

from django.db.models import Q

# day first (en-GB), like the UI
FULL_DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d %B %Y",
)
MONTH_YEAR_FORMATS = ("%b %Y", "%B %Y")
MIN_SEARCH_YEAR, MAX_SEARCH_YEAR = 1900, 2100


def tryParseDate(term, formats):
    for fmt in formats:
        try:
            return datetime.strptime(term, fmt)
        except ValueError:
            continue
    return None


def parseSearchDate(term):
    """(year, month | None, day | None) for a date-like term, else None."""
    term = " ".join(term.split())
    if re.fullmatch(r"[0-9]{4}", term):
        year = int(term)
        return (
            (year, None, None) if MIN_SEARCH_YEAR <= year <= MAX_SEARCH_YEAR else None
        )
    parsed = tryParseDate(term, FULL_DATE_FORMATS)
    if parsed:
        return (parsed.year, parsed.month, parsed.day)
    parsed = tryParseDate(term, MONTH_YEAR_FORMATS)
    if parsed:
        return (parsed.year, parsed.month, None)
    return None


def getMatchingChoices(word, labels):
    """Values whose label or value contains the word; an exact match wins
    (so "active" isn't also "Inactive", "male" isn't also "Female")."""
    word = word.lower()
    options = [
        (value, (str(label).lower(), str(value).lower()))
        for value, label in labels.items()
    ]
    exact = [value for value, names in options if word in names]
    return exact or [
        value for value, names in options if any(word in name for name in names)
    ]


def buildSearchQ(term, text_fields, date_fields=(), choice_fields=()):
    """AND over the words, OR over the columns, as one Q.

    Only for single-valued columns: with a multi-valued join (e.g. groups__name) one Q
    makes every word match the same related row. Lists use applySearch().
    """
    query = Q()
    for word_q in getSearchWordQs(term, text_fields, date_fields, choice_fields):
        query &= word_q
    return query


def applySearch(queryset, term, text_fields, date_fields=(), choice_fields=()):
    """Filter a list by the search box. One filter() per word, so with a multi-valued
    join each word may match a different related row ("radiologist technologist")."""
    for word_q in getSearchWordQs(term, text_fields, date_fields, choice_fields):
        queryset = queryset.filter(word_q)
    return queryset


def getSearchWordQs(term, text_fields, date_fields=(), choice_fields=()):
    """One Q per word: OR over the columns.

    text_fields: field paths matched with icontains.
    date_fields: date field paths; for a DateTimeField pass "<field>__date" (TIME_ZONE).
    choice_fields: (field path, {value: display label}) pairs.
    A term that is one date as a whole ("04 Mar 1962") is one word.
    """
    # shortcut: icontains is a table scan; add pg_trgm GIN indexes when a list passes ~50k rows
    term = " ".join(term.split())
    words = [term] if parseSearchDate(term) else term.split(" ")
    word_qs = []
    for word in words:
        word_q = Q()
        for field in text_fields:
            word_q |= Q(**{f"{field}__icontains": word})
        date_parts = parseSearchDate(word)
        if date_parts:
            year, month, day = date_parts
            for field in date_fields:
                lookups = {f"{field}__year": year}
                if month:
                    lookups[f"{field}__month"] = month
                if day:
                    lookups[f"{field}__day"] = day
                word_q |= Q(**lookups)
        for field, labels in choice_fields:
            values = getMatchingChoices(word, labels)
            if values:
                word_q |= Q(**{f"{field}__in": values})
        word_qs.append(word_q)
    return word_qs
