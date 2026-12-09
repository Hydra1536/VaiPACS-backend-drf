import json
import logging
import uuid
from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNotAudited
from app_ris.models import Patient
from app_ris.test_utils import PHI_MARKER, makePatient, makeStaff
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

LIST_URL = "app_ris:v1:admin-patient-list"
DETAIL_URL = "app_ris:v1:admin-patient-detail"


def patientBody(**overrides):
    body = {
        "mrn": "MRN-100001",
        "first_name": "Test",
        "last_name": "Patient",
        "birth_date": "1980-05-17",
        "sex": "F",
    }
    body.update(overrides)
    return body


def detailUrl(pk):
    return reverse(DETAIL_URL, kwargs={"pk": pk})


@pytest.fixture
def desk(db):
    return makeStaff("Front desk", email="desk@example.com")


@pytest.mark.django_db
class TestCreatePatient:
    def test_create_patient(self, desk):
        user, client = desk

        resp = client.post(reverse(LIST_URL), patientBody(), format="json")

        data = assertSuccess(resp, 201)
        patient = Patient.objects.get(mrn="MRN-100001")
        assert data["id"] == str(patient.pk)
        assert uuid.UUID(data["id"])
        assert set(data) == {
            "id",
            "mrn",
            "first_name",
            "last_name",
            "birth_date",
            "sex",
        }
        assert patient.created_by == user
        assert patient.deleted_at is None
        row = assertAudited(audit_actions.PATIENT_CREATE, actor=user, target=patient)
        assert row.target_repr == str(patient.pk)  # never the name or MRN
        assert row.category == "write"

    def test_create_patient_mrn_taken(self, desk):
        _, client = desk
        client.post(reverse(LIST_URL), patientBody(), format="json")

        # same MRN in a different case is the same MRN
        resp = client.post(
            reverse(LIST_URL), patientBody(mrn="mrn-100001"), format="json"
        )

        assertError(resp, 409, "mrn_taken")
        assert Patient.objects.count() == 1

    def test_create_patient_invalid(self, desk):
        _, client = desk
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()

        resp = client.post(
            reverse(LIST_URL),
            patientBody(birth_date=tomorrow, sex="X", last_name=""),
            format="json",
        )

        assertValidationError(resp, "birth_date", "sex", "last_name")
        assert Patient.objects.count() == 0

    def test_create_patient_missing_fields(self, desk):
        _, client = desk

        resp = client.post(reverse(LIST_URL), {}, format="json")

        assertValidationError(
            resp, "mrn", "first_name", "last_name", "birth_date", "sex"
        )

    def test_create_patient_birth_date_today_is_valid(self, desk):
        _, client = desk
        today = timezone.localdate().isoformat()

        resp = client.post(
            reverse(LIST_URL), patientBody(birth_date=today), format="json"
        )

        assertSuccess(resp, 201)

    @pytest.mark.parametrize(
        "field,length,status_code",
        [
            ("mrn", 32, 201),
            ("mrn", 33, 422),
            ("first_name", 80, 201),
            ("first_name", 81, 422),
            ("last_name", 80, 201),
            ("last_name", 81, 422),
        ],
    )
    def test_create_patient_lengths(self, desk, field, length, status_code):
        _, client = desk

        resp = client.post(
            reverse(LIST_URL), patientBody(**{field: "A" * length}), format="json"
        )

        if status_code == 201:
            assertSuccess(resp, 201)
        else:
            assertValidationError(resp, field)
            assert Patient.objects.count() == 0

    def test_create_patient_mass_assignment(self, desk):
        user, client = desk
        other, _ = makeStaff("Technologist")
        forced_id = str(uuid.uuid4())

        resp = client.post(
            reverse(LIST_URL),
            patientBody(
                id=forced_id,
                created_by=other.pk,
                deleted_at="2020-01-01T00:00:00Z",
                created_at="2000-01-01T00:00:00Z",
            ),
            format="json",
        )

        data = assertSuccess(resp, 201)
        patient = Patient.objects.get()
        assert data["id"] != forced_id
        assert patient.created_by == user
        assert patient.deleted_at is None
        assert patient.created_at.year != 2000

    @pytest.mark.parametrize(
        "text",
        ["<script>alert(1)</script>", "Robert'); DROP TABLE app_ris_patient;--"],
    )
    def test_create_patient_hostile_text_stored_inert(self, desk, text):
        _, client = desk

        resp = client.post(
            reverse(LIST_URL), patientBody(last_name=text), format="json"
        )

        data = assertSuccess(resp, 201)
        assert data["last_name"] == text  # returned as JSON text, never executed
        assert Patient.objects.filter(last_name=text).count() == 1


@pytest.mark.django_db
class TestSearchPatients:
    def seedPatients(self, user):
        return {
            "smith": makePatient(
                user, mrn="MRN-AAA", last_name="Smithson", first_name="Ann"
            ),
            "jones": makePatient(
                user, mrn="MRN-BBB", last_name="Jones", first_name="Bob"
            ),
            "ann": makePatient(
                user, mrn="MRN-CCC", last_name="Zed", first_name="Annabel"
            ),
        }

    def search(self, client, q):
        return client.get(reverse(LIST_URL), {"q": q})

    def test_search_by_mrn_case_insensitive(self, desk):
        user, client = desk
        patients = self.seedPatients(user)

        resp = self.search(client, "mrn-aaa")

        rows = assertPaginated(resp)
        assert [row["id"] for row in rows] == [str(patients["smith"].pk)]

    def test_search_mrn_matches_anywhere(self, desk):
        user, client = desk
        patients = self.seedPatients(user)

        rows = assertPaginated(self.search(client, "n-bb"))

        assert [row["id"] for row in rows] == [str(patients["jones"].pk)]

    def test_search_last_name_contains_mixed_case(self, desk):
        user, client = desk
        patients = self.seedPatients(user)

        rows = assertPaginated(self.search(client, "iThSo"))

        assert [row["id"] for row in rows] == [str(patients["smith"].pk)]

    def test_search_first_name_contains(self, desk):
        user, client = desk
        patients = self.seedPatients(user)

        rows = assertPaginated(self.search(client, "ann"))

        assert {row["id"] for row in rows} == {
            str(patients["smith"].pk),
            str(patients["ann"].pk),
        }

    def test_search_excludes_soft_deleted(self, desk):
        user, client = desk
        patients = self.seedPatients(user)
        Patient.objects.filter(pk=patients["jones"].pk).update(
            deleted_at=timezone.now()
        )

        assert assertPaginated(self.search(client, "Jones")) == []

    @pytest.mark.parametrize("q", ["a", " "])
    def test_search_too_short(self, desk, q):
        _, client = desk

        resp = self.search(client, q)

        assertValidationError(resp, "q")

    def test_search_empty_q_lists_newest_first(self, desk):
        # an empty ?q= means "no search", same as leaving it out
        user, client = desk
        makePatient(user)

        resp = self.search(client, "")

        assert len(assertPaginated(resp)) == 1

    def test_search_too_long(self, desk):
        _, client = desk

        assertValidationError(self.search(client, "A" * 81), "q")

    @pytest.mark.parametrize("q", ["' OR 1=1--", "%_", "%%", "_a", "\\"])
    def test_search_injection(self, desk, q):
        user, client = desk
        self.seedPatients(user)

        resp = self.search(client, q)

        # a single "\" is 1 character: too short (422), the rest are literal text
        if len(q) < 2:
            assertValidationError(resp, "q")
        else:
            assert assertPaginated(resp) == []  # no wildcard match-all

    def test_search_without_q_lists_newest_first_paginated(self, desk):
        user, client = desk
        for _ in range(12):
            makePatient(user)

        body = client.get(reverse(LIST_URL)).json()

        assert body["count"] == 12
        assert len(body["results"]) == 10
        assert body["next"] is not None

    def test_search_audited_without_search_text(self, desk):
        user, client = desk
        self.seedPatients(user)

        self.search(client, "Smithson")

        row = assertAudited(audit_actions.PATIENT_SEARCH, actor=user)
        assert row.changes == {"has_query": True, "results": 1}
        assert "Smithson" not in json.dumps(row.changes)


@pytest.mark.django_db
class TestPatientDetail:
    def test_get_patient(self, desk):
        user, client = desk
        patient = makePatient(user)

        data = assertSuccess(client.get(detailUrl(patient.pk)))

        assert data["id"] == str(patient.pk)
        assert data["mrn"] == patient.mrn

    def test_patient_view_audited_no_phi(self, desk, caplog):
        user, client = desk
        patient = makePatient(
            user, first_name=PHI_MARKER, last_name=PHI_MARKER, mrn="MRN-PHIMARK"
        )

        with caplog.at_level(logging.DEBUG):
            resp = client.get(detailUrl(patient.pk))

        assertSuccess(resp)
        row = assertAudited(audit_actions.PATIENT_VIEW, actor=user, target=patient)
        assert row.target_repr == str(patient.pk)
        assert row.category == "read"
        for audit_row in AuditLog.objects.all():
            blob = f"{audit_row.target_repr} {json.dumps(audit_row.changes)}"
            assert PHI_MARKER not in blob
            assert "MRN-PHIMARK" not in blob
        assert PHI_MARKER not in caplog.text
        assert "MRN-PHIMARK" not in caplog.text

    def test_patient_not_found(self, desk):
        _, client = desk

        unknown = client.get(detailUrl(uuid.uuid4()))
        not_uuid = client.get("/ris/v1/admin/patients/not-a-uuid")

        assertError(unknown, 404, "not_found")
        assertError(not_uuid, 404, "not_found")
        assertNotAudited(audit_actions.PATIENT_VIEW)

    def test_soft_deleted_patient_is_404(self, desk):
        user, client = desk
        patient = makePatient(user, deleted_at=timezone.now())

        assertError(client.get(detailUrl(patient.pk)), 404, "not_found")
        assertError(
            client.patch(detailUrl(patient.pk), {"last_name": "New"}, format="json"),
            404,
            "not_found",
        )

    def test_patient_no_store(self, desk):
        user, client = desk
        patient = makePatient(user)

        for resp in (
            client.get(detailUrl(patient.pk)),
            client.get(reverse(LIST_URL), {"q": "Pat"}),
        ):
            assert "no-store" in resp.headers.get("Cache-Control", "")


@pytest.mark.django_db
class TestUpdatePatient:
    def test_patch_patient(self, desk):
        user, client = desk
        patient = makePatient(user, last_name="Old")

        resp = client.patch(detailUrl(patient.pk), {"last_name": "New"}, format="json")

        data = assertSuccess(resp)
        patient.refresh_from_db()
        assert data["last_name"] == patient.last_name == "New"
        row = assertAudited(audit_actions.PATIENT_UPDATE, actor=user, target=patient)
        assert row.changes == {"fields": ["last_name"]}  # names only, never values
        assert row.target_repr == str(patient.pk)

    def test_patch_without_change_is_not_audited(self, desk):
        user, client = desk
        patient = makePatient(user, last_name="Same")

        resp = client.patch(detailUrl(patient.pk), {"last_name": "Same"}, format="json")

        assertSuccess(resp)
        assertNotAudited(audit_actions.PATIENT_UPDATE)

    def test_patch_mrn_taken(self, desk):
        user, client = desk
        makePatient(user, mrn="MRN-ONE")
        other = makePatient(user, mrn="MRN-TWO")

        resp = client.patch(detailUrl(other.pk), {"mrn": "mrn-one"}, format="json")

        assertError(resp, 409, "mrn_taken")
        other.refresh_from_db()
        assert other.mrn == "MRN-TWO"

    def test_patch_keeping_own_mrn_is_fine(self, desk):
        user, client = desk
        patient = makePatient(user, mrn="MRN-ONE")

        resp = client.patch(detailUrl(patient.pk), {"mrn": "MRN-ONE"}, format="json")

        assertSuccess(resp)

    def test_patch_invalid(self, desk):
        user, client = desk
        patient = makePatient(user)
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()

        resp = client.patch(
            detailUrl(patient.pk),
            {"birth_date": tomorrow, "sex": "X", "first_name": "A" * 81},
            format="json",
        )

        assertValidationError(resp, "birth_date", "sex", "first_name")

    def test_patch_mass_assignment(self, desk):
        user, client = desk
        patient = makePatient(user)
        other, _ = makeStaff("Technologist")
        original_id = patient.pk

        resp = client.patch(
            detailUrl(patient.pk),
            {
                "id": str(uuid.uuid4()),
                "created_by": other.pk,
                "deleted_at": "2020-01-01T00:00:00Z",
            },
            format="json",
        )

        assertSuccess(resp)
        patient.refresh_from_db()
        assert patient.pk == original_id
        assert patient.created_by == user
        assert patient.deleted_at is None

    def test_patch_unknown_uuid(self, desk):
        _, client = desk

        resp = client.patch(detailUrl(uuid.uuid4()), {"last_name": "X"}, format="json")

        assertError(resp, 404, "not_found")


@pytest.mark.django_db
class TestPatientAuthMatrix:
    @pytest.mark.parametrize("role", ["Technologist", "Radiologist"])
    def test_patient_role_matrix_view_only(self, desk, role):
        user, _ = desk
        patient = makePatient(user)
        _, client = makeStaff(role)

        assertPaginated(client.get(reverse(LIST_URL)))
        assertSuccess(client.get(detailUrl(patient.pk)))
        assertError(
            client.post(reverse(LIST_URL), patientBody(), format="json"),
            403,
            "permission_denied",
        )
        assertError(
            client.patch(detailUrl(patient.pk), {"last_name": "X"}, format="json"),
            403,
            "permission_denied",
        )
        assert Patient.objects.count() == 1
        patient.refresh_from_db()
        assert patient.last_name != "X"

    def test_patient_role_matrix_admin_has_no_clinical_access(self, desk):
        user, _ = desk
        patient = makePatient(user)
        _, client = makeStaff("Admin")

        assertError(client.get(reverse(LIST_URL)), 403, "permission_denied")
        assertError(client.get(detailUrl(patient.pk)), 403, "permission_denied")
        assertError(
            client.post(reverse(LIST_URL), patientBody(), format="json"),
            403,
            "permission_denied",
        )

    def test_patient_role_matrix_no_role(self, db):
        _, client = makeStaff(None)

        assertError(client.get(reverse(LIST_URL)), 403, "permission_denied")

    def test_patient_role_matrix_norm_user(self, create_user_and_client_for_test_case):
        _, client, _ = create_user_and_client_for_test_case()

        assertError(client.get(reverse(LIST_URL)), 403, "permission_denied")

    def test_patient_role_matrix_anonymous(self, desk, api_client):
        user, _ = desk
        patient = makePatient(user)

        for resp in (
            api_client.get(reverse(LIST_URL)),
            api_client.post(reverse(LIST_URL), patientBody(), format="json"),
            api_client.get(detailUrl(patient.pk)),
            api_client.patch(detailUrl(patient.pk), {}, format="json"),
        ):
            assert resp.status_code == 401, resp.content
            assert patient.last_name not in json.dumps(resp.json())


@pytest.mark.django_db
class TestSearchPatientsColumns:
    """`q` across every column: MRN, names, sex label, date of birth."""

    @pytest.fixture
    def people(self, desk):
        user, _ = desk
        return {
            "alice": makePatient(
                user,
                mrn="MRN-AAA111",
                first_name="Alice",
                last_name="Smithson",
                birth_date=date(1962, 3, 4),
                sex="F",
            ),
            "bob": makePatient(
                user,
                mrn="MRN-BBB222",
                first_name="Bob",
                last_name="Smith",
                birth_date=date(1962, 4, 3),
                sex="M",
            ),
            "carol": makePatient(
                user,
                mrn="MRN-CCC333",
                first_name="Carol",
                last_name="Jones",
                birth_date=date(1970, 7, 21),
                sex="O",
            ),
            "dan": makePatient(
                user,
                mrn="MRN-DDD444",
                first_name="Dan",
                last_name="Dunn",
                birth_date=date(1985, 1, 1),
                sex="U",
            ),
        }

    def search(self, client, q, **params):
        return client.get(reverse(LIST_URL), {"q": q, **params})

    def names(self, client, q, **params):
        rows = assertPaginated(self.search(client, q, **params))
        return [row["id"] for row in rows]

    def ids(self, people, *keys):
        return [str(people[key].pk) for key in keys]

    # BT1.60
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("bbb2", ["bob"]),  # MRN part
            ("MRN-CCC", ["carol"]),
            ("carol", ["carol"]),
            ("DUNN", ["dan"]),
            ("female", ["alice"]),  # exact label wins: not also Male
            ("male", ["bob"]),  # exact: Female does not contain-match
            ("Other", ["carol"]),
            ("unknown", ["dan"]),
            ("fe", ["alice"]),  # partial label
            ("ma", ["bob", "alice"]),  # Male + Female, sorted by last name
        ],
    )
    def test_each_column_is_searchable(self, desk, people, q, expected):
        assert self.names(desk[1], q) == self.ids(people, *expected)

    # BT1.61
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("04/03/1962", ["alice"]),  # day first: 4 March
            ("04-03-1962", ["alice"]),
            ("04.03.1962", ["alice"]),
            ("1962-03-04", ["alice"]),
            ("1962/03/04", ["alice"]),
            ("4 Mar 1962", ["alice"]),
            ("4 March 1962", ["alice"]),
            ("03/04/1962", ["bob"]),  # 3 April
            ("Apr 1962", ["bob"]),
            ("March 1962", ["alice"]),
            ("1962", ["bob", "alice"]),
            ("21 July 1970", ["carol"]),
            ("1985", ["dan"]),
            ("31/02/1962", []),  # impossible date: plain text, no match
            ("29/02/2023", []),
            ("1899", []),  # outside 1900-2100: plain text
        ],
    )
    def test_birth_date_formats_day_first(self, desk, people, q, expected):
        assert self.names(desk[1], q) == self.ids(people, *expected)

    # BT1.62
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("smith 1962", ["bob", "alice"]),
            ("1962 smith", ["bob", "alice"]),
            ("smith 04/03/1962", ["alice"]),
            ("smithson 1970", []),
            ("female 1962", ["alice"]),
            ("male 1962", ["bob"]),
            ("jones 1962", []),
            ("alice smithson", ["alice"]),
            ("smithson alice", ["alice"]),
            ("alice bob", []),  # both words must hit the same patient
            ("mrn aaa", ["alice"]),
            ("alice     smithson", ["alice"]),  # runs of spaces collapse
        ],
    )
    def test_every_word_must_match_the_same_patient(self, desk, people, q, expected):
        assert self.names(desk[1], q) == self.ids(people, *expected)

    # BT1.63
    def test_search_pages_and_keeps_the_name_order(self, desk, people):
        _, client = desk

        body = self.search(client, "mrn", page_size=2).json()

        assert body["count"] == 4 and len(body["results"]) == 2
        assert [r["id"] for r in body["results"]] == self.ids(people, "dan", "carol")
        assert body["next"] is not None

    # BT1.64
    def test_soft_deleted_patient_is_not_found_by_any_column(self, desk, people):
        _, client = desk
        Patient.objects.filter(pk=people["alice"].pk).update(deleted_at=timezone.now())

        for q in ("Smithson", "MRN-AAA111", "04/03/1962", "female"):
            assert str(people["alice"].pk) not in self.names(client, q)

    # BT1.65
    @pytest.mark.parametrize(
        "q,ok",
        [
            ("a", False),
            (" a ", False),
            ("  ", False),
            ("ab", True),
            ("a" * 80, True),
            ("a" * 81, False),
            (" " + "a" * 80 + " ", True),
        ],
    )
    def test_length_rules_are_2_to_80_after_trimming(self, desk, people, q, ok):
        resp = self.search(desk[1], q)

        if ok:
            assertPaginated(resp)
        else:
            assertValidationError(resp, "q")

    # BT1.66
    @pytest.mark.parametrize(
        "q",
        [
            "%%",
            "__",
            "%_",
            "' OR '1'='1",
            "1; DROP TABLE app_ris_patient;--",
            '" OR ""="',
            "a\\",
            "ab\x00cd",
            "ünï😀",
            "<script>alert(1)</script>",
            "{{7*7}}",
            "$(id) `id`",
            "‮rtl ​zero",
        ],
    )
    def test_injection_strings_are_inert_never_a_500(self, desk, people, q):
        resp = self.search(desk[1], q)

        assert resp.status_code in (200, 422), resp.content
        if resp.status_code == 200:
            assert assertPaginated(resp) == []
        assert Patient.objects.count() == 4

    # BT1.67
    def test_audit_has_the_flag_and_count_but_no_text_or_dates(self, desk, people):
        user, client = desk

        self.search(client, "04/03/1962 Smithson")

        row = assertAudited(audit_actions.PATIENT_SEARCH, actor=user)
        assert row.changes == {"has_query": True, "results": 1}
        dumped = f"{row.changes} {row.target_repr} {row.user_agent}"
        assert "1962" not in dumped and "mithson" not in dumped

    # BT1.68
    def test_search_text_is_not_logged_or_echoed(self, desk, people, caplog):
        _, client = desk

        with caplog.at_level(logging.DEBUG):
            self.search(client, PHI_MARKER)
            resp = self.search(client, "x" + PHI_MARKER * 10)  # > 80 characters

        assertValidationError(resp, "q")
        assert PHI_MARKER not in caplog.text and PHI_MARKER not in resp.content.decode()

    # BT1.69
    def test_search_never_returns_a_patient_the_row_gate_hides(
        self, people, api_client
    ):
        _, no_role = makeStaff(None)

        assertError(self.search(no_role, "alice"), 403, "permission_denied")
        assert self.search(api_client, "alice").status_code == 401
