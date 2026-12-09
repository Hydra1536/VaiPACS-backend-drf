"""Pure report helpers: template sections, default template, merge, author check."""

from types import SimpleNamespace

import pytest
from rest_framework.exceptions import PermissionDenied

from app_report.models import ReportTemplate
from app_report.utils import (
    FALLBACK_SECTIONS,
    assertAuthor,
    getDefaultTemplate,
    mergeSections,
    sectionsFromTemplate,
)

SECTIONS = [
    {"key": "technique", "title": "Technique", "default_text": "Default T"},
    {"key": "findings", "title": "Findings", "default_text": ""},
    {"key": "impression", "title": "Impression", "default_text": ""},
]
STORED = [
    {"key": "technique", "title": "Technique", "text": "t"},
    {"key": "findings", "title": "Findings", "text": "f"},
    {"key": "impression", "title": "Impression", "text": "i"},
]


def makeTemplate(name, procedure="mri_brain_stroke", active=True):
    return ReportTemplate.objects.create(
        name=name, procedure=procedure, sections=SECTIONS, is_active=active
    )


class TestSectionsFromTemplate:
    # BT5.81
    def test_template_maps_default_text_to_text_in_order(self):
        template = SimpleNamespace(sections=SECTIONS)

        assert sectionsFromTemplate(template) == [
            {"key": "technique", "title": "Technique", "text": "Default T"},
            {"key": "findings", "title": "Findings", "text": ""},
            {"key": "impression", "title": "Impression", "text": ""},
        ]

    # BT5.82
    def test_none_gives_findings_and_impression(self):
        result = sectionsFromTemplate(None)

        assert [s["key"] for s in result] == ["findings", "impression"]
        assert all(s["text"] == "" and "default_text" not in s for s in result)
        assert FALLBACK_SECTIONS[0].get("default_text") == ""  # source not mutated


@pytest.mark.django_db
class TestGetDefaultTemplate:
    # BT5.83
    def test_the_single_active_template_is_returned(self):
        template = ReportTemplate.objects.get(name="MRI Brain: stroke protocol")

        assert getDefaultTemplate("mri_brain_stroke") == template

    # BT5.84
    def test_none_when_there_are_none(self):
        ReportTemplate.objects.update(is_active=False)

        assert getDefaultTemplate("mri_brain_stroke") is None
        assert getDefaultTemplate("unknown_procedure") is None

    # BT5.85
    def test_none_when_there_are_several(self):
        makeTemplate("Second")

        assert getDefaultTemplate("mri_brain_stroke") is None

    # BT5.86
    def test_inactive_and_other_procedure_templates_do_not_count(self):
        makeTemplate("Inactive", active=False)
        makeTemplate("Elsewhere", procedure="ct_head_synthetic")

        found = getDefaultTemplate("mri_brain_stroke")

        assert found is not None and found.name == "MRI Brain: stroke protocol"


class TestMergeSections:
    # BT5.87
    def test_keeps_stored_order_and_titles_with_submitted_text(self):
        submitted = [
            {"key": "impression", "text": "I2"},
            {"key": "technique", "text": "T2"},
            {"key": "findings", "text": "F2"},
        ]

        assert mergeSections(STORED, submitted) == [
            {"key": "technique", "title": "Technique", "text": "T2"},
            {"key": "findings", "title": "Findings", "text": "F2"},
            {"key": "impression", "title": "Impression", "text": "I2"},
        ]

    # BT5.88
    @pytest.mark.parametrize(
        "keys",
        [
            ["technique", "findings"],
            ["technique", "findings", "impression", "extra"],
            ["technique", "findings", "other"],
            [],
        ],
        ids=["missing", "extra", "renamed", "empty"],
    )
    def test_key_mismatch_returns_none(self, keys):
        submitted = [{"key": key, "text": "x"} for key in keys]

        assert mergeSections(STORED, submitted) is None

    # BT5.89
    def test_submitted_title_cannot_rename_a_section(self):
        submitted = [{"key": s["key"], "title": "HACKED", "text": "x"} for s in STORED]

        merged = mergeSections(STORED, submitted)

        assert [s["title"] for s in merged] == ["Technique", "Findings", "Impression"]

    # BT5.90
    def test_does_not_mutate_inputs(self):
        stored = [dict(item) for item in STORED]
        submitted = [{"key": s["key"], "text": "new"} for s in STORED]

        mergeSections(stored, submitted)

        assert stored == STORED
        assert all(item["text"] == "new" for item in submitted)


class TestAssertAuthor:
    # BT5.91
    def test_author_passes(self):
        assertAuthor(SimpleNamespace(author_id=7), SimpleNamespace(pk=7))

    # BT5.92
    def test_other_user_gets_not_author(self):
        with pytest.raises(PermissionDenied) as caught:
            assertAuthor(SimpleNamespace(author_id=7), SimpleNamespace(pk=8))

        assert caught.value.get_codes() == "not_author"
