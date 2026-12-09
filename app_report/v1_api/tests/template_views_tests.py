"""Report template list: seeded stroke template, active-only, procedure filter, roles."""

import pytest
from django.urls import reverse

from app_report.models import ReportTemplate
from app_ris.test_utils import makeStaff
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertValidationError,
)

LIST_URL = reverse("app_report:v1:admin-report-template-list")
SEEDED_NAME = "MRI Brain: stroke protocol"
# migration 0003: one template per other seeded procedure
OTHER_SEEDED_NAMES = [
    "CT Head report",
    "Chest X-ray report",
    "MRI Brain: routine report",
    "MRI Spine report",
]
SEEDED_COUNT = 1 + len(OTHER_SEEDED_NAMES)
SEEDED_KEYS = [
    "clinical_information",
    "technique",
    "comparison",
    "findings",
    "impression",
]
TECHNIQUE_TEXT = (
    "MRI brain, stroke protocol: AX DWI and ADC, 3D post-contrast, "
    "AX SWAN, AX T1, AX T2 FLAIR, AX T2."
)
OTHER_SECTIONS = [
    {"key": "findings", "title": "Findings", "default_text": ""},
    {"key": "impression", "title": "Impression", "default_text": ""},
]


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


def makeTemplate(name, procedure="mri_brain_stroke", active=True):
    # procedure is a free CharField at DB level: lets us fake a second procedure
    return ReportTemplate.objects.create(
        name=name, procedure=procedure, sections=OTHER_SECTIONS, is_active=active
    )


@pytest.mark.django_db
class TestTemplateList:
    # BT5.1
    def test_seeded_stroke_template_sections_in_order(self, radiologist):
        rows = assertPaginated(
            radiologist[1].get(LIST_URL, {"procedure": "mri_brain_stroke"})
        )

        assert len(rows) == 1
        row = rows[0]
        assert set(row) == {"id", "name", "procedure", "sections"}
        assert row["name"] == SEEDED_NAME
        assert row["procedure"] == "mri_brain_stroke"
        assert [s["key"] for s in row["sections"]] == SEEDED_KEYS
        assert all(set(s) == {"key", "title", "default_text"} for s in row["sections"])
        defaults = {s["key"]: s["default_text"] for s in row["sections"]}
        assert defaults["technique"] == TECHNIQUE_TEXT
        assert [defaults[k] for k in SEEDED_KEYS if k != "technique"] == [""] * 4

    # BT5.2
    def test_inactive_templates_are_hidden(self, radiologist):
        makeTemplate("Zeta inactive", active=False)
        makeTemplate("Alpha active")

        names = [r["name"] for r in assertPaginated(radiologist[1].get(LIST_URL))]

        # ordered by name (full order of "CT"/"Chest" depends on the DB collation)
        assert set(names) == {"Alpha active", SEEDED_NAME, *OTHER_SEEDED_NAMES}
        assert names[0] == "Alpha active" and len(names) == SEEDED_COUNT + 1

    # BT5.3
    def test_procedure_filter(self, radiologist):
        makeTemplate("Other procedure template", procedure="ct_head_synthetic")

        mine = assertPaginated(
            radiologist[1].get(LIST_URL, {"procedure": "mri_brain_stroke"})
        )
        everything = assertPaginated(radiologist[1].get(LIST_URL))

        assert [r["name"] for r in mine] == [SEEDED_NAME]
        assert len(everything) == SEEDED_COUNT + 1

    # BT5.4
    @pytest.mark.parametrize(
        "value", ["nope", "MRI_BRAIN_STROKE", "' OR '1'='1", "mri_brain_stroke "]
    )
    def test_bad_procedure_is_422(self, radiologist, value):
        resp = radiologist[1].get(LIST_URL, {"procedure": value})

        assertValidationError(resp, "procedure")

    # BT5.4a
    def test_blank_procedure_is_no_filter(self, radiologist):
        # house rule for every list query: a blank optional filter is ignored
        rows = assertPaginated(radiologist[1].get(LIST_URL, {"procedure": ""}))

        assert len(rows) == SEEDED_COUNT

    # BT5.5
    def test_page_size_and_unknown_params(self, radiologist):
        for number in range(3):
            makeTemplate(f"Extra {number}")

        resp = radiologist[1].get(LIST_URL, {"page_size": 2, "evil": "1"})

        body = resp.json()
        assert resp.status_code == 200
        assert body["count"] == SEEDED_COUNT + 3 and len(body["results"]) == 2

    # BT5.6
    def test_only_json_no_html_and_no_extra_keys(self, radiologist):
        resp = radiologist[1].get(LIST_URL)

        assert resp["Content-Type"].startswith("application/json")
        assert "created_at" not in resp.content.decode()


@pytest.mark.django_db
class TestTemplateAuth:
    # BT5.7
    def test_anonymous_is_401(self, api_client):
        assert api_client.get(LIST_URL).status_code == 401

    # BT5.8
    @pytest.mark.parametrize("role", ["Front desk", "Technologist", "Admin", None])
    def test_other_roles_are_403(self, role):
        resp = makeStaff(role)[1].get(LIST_URL)

        assertError(resp, 403, "permission_denied")

    # BT5.9
    def test_radiologist_is_200(self, radiologist):
        assertPaginated(radiologist[1].get(LIST_URL))

    # BT5.10
    def test_non_admin_user_type_is_403(self, create_user_and_client_for_test_case):
        _, client, _ = create_user_and_client_for_test_case()

        assert client.get(LIST_URL).status_code == 403

    # BT5.11
    def test_write_methods_not_allowed(self, radiologist):
        before = ReportTemplate.objects.count()

        for method in ("post", "put", "patch", "delete"):
            resp = getattr(radiologist[1], method)(LIST_URL, {}, format="json")
            assert resp.status_code in (403, 405), method

        assert ReportTemplate.objects.count() == before
