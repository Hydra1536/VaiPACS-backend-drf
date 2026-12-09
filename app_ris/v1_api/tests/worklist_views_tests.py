import json
import logging
from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.test_utils import assertAudited
from app_ris.models import Order
from app_ris.test_utils import (
    PHI_MARKER,
    assertWorklistPage,
    makeOrder,
    makePatient,
    makeStaff,
)
from utils_common.test_utils import assertError, assertValidationError

URL = "app_ris:v1:admin-worklist"
ROW_KEYS = {
    "id",
    "accession_number",
    "ris_number",
    "priority",
    "status",
    "status_label",
    "procedure",
    "procedure_label",
    "created_at",
    "reading_physician",
    "patient",
    "study_id",
    "version",  # sent back on PATCH orders/<id> from the row menu
}


@pytest.fixture
def desk(db):
    return makeStaff("Front desk", email="desk@example.com")


@pytest.fixture
def patient(desk):
    return makePatient(desk[0])


def daysAgo(count):
    return timezone.localdate() - timedelta(days=count)


def worklist(client, **params):
    return client.get(reverse(URL), params)


@pytest.mark.django_db
class TestWorklist:
    def test_worklist_sort(self, desk, patient):
        user, client = desk
        routine_new = makeOrder(patient, user, daysAgo(1), priority="routine")
        stat_old = makeOrder(patient, user, daysAgo(5), priority="stat")
        urgent = makeOrder(patient, user, daysAgo(3), priority="urgent")
        stat_new = makeOrder(patient, user, daysAgo(2), priority="stat")
        routine_old = makeOrder(patient, user, daysAgo(4), priority="routine")

        rows = assertWorklistPage(worklist(client))

        assert [row["id"] for row in rows] == [
            str(order.pk)
            for order in (stat_new, stat_old, urgent, routine_new, routine_old)
        ]

    def test_worklist_empty(self, desk):
        _, client = desk

        assert assertWorklistPage(worklist(client)) == []

    def test_worklist_filters(self, desk, patient):
        user, client = desk
        scheduled = makeOrder(patient, user, daysAgo(1), priority="stat")
        cancelled = makeOrder(patient, user, daysAgo(2), status="cancelled")
        reported = makeOrder(
            patient, user, daysAgo(3), status="reported", priority="urgent"
        )

        def ids(**params):
            return {row["id"] for row in assertWorklistPage(worklist(client, **params))}

        assert ids(status="cancelled") == {str(cancelled.pk)}
        assert ids(status="scheduled,cancelled") == {
            str(scheduled.pk),
            str(cancelled.pk),
        }
        assert ids(status="scheduled, reported") == {
            str(scheduled.pk),
            str(reported.pk),
        }
        assert ids(priority="stat") == {str(scheduled.pk)}
        assert ids(priority="urgent", status="reported") == {str(reported.pk)}
        assert ids(priority="urgent", status="cancelled") == set()
        assert ids(**{"from": daysAgo(2).isoformat()}) == {
            str(scheduled.pk),
            str(cancelled.pk),
        }
        assert ids(to=daysAgo(2).isoformat()) == {str(cancelled.pk), str(reported.pk)}
        # both bounds are inclusive
        assert ids(
            **{"from": daysAgo(2).isoformat(), "to": daysAgo(2).isoformat()}
        ) == {str(cancelled.pk)}

    def test_worklist_filter_validation(self, desk):
        _, client = desk

        assertValidationError(
            worklist(
                client, **{"from": daysAgo(1).isoformat(), "to": daysAgo(3).isoformat()}
            ),
            "from",
        )
        assertValidationError(worklist(client, status="bogus"), "status")
        assertValidationError(worklist(client, status="scheduled,bogus"), "status")
        assertValidationError(worklist(client, status=","), "status")
        assertValidationError(worklist(client, priority="critical"), "priority")
        assertValidationError(worklist(client, **{"from": "not-a-date"}), "from")
        assertValidationError(worklist(client, to="2026-13-45"), "to")

    @pytest.mark.parametrize("value", ["' OR 1=1--", "scheduled;DROP TABLE x", "%"])
    def test_worklist_injection_in_status_is_422(self, desk, value):
        _, client = desk

        assertValidationError(worklist(client, status=value), "status")

    def test_worklist_page_cap(self, desk, patient):
        user, _ = desk
        _, client = makeStaff("Technologist")
        Order.objects.bulk_create(
            Order(
                patient=patient,
                accession_number=f"ACC-BULK-{index:04d}",
                ris_number=f"RIS-BULK-{index:04d}",
                priority="routine",
                clinical_indication="Synthetic",
                referring_physician="Dr. Test",
                created_by=user,
            )
            for index in range(105)
        )

        capped = client.get(reverse(URL), {"page_size": 101}).json()
        default = client.get(reverse(URL)).json()
        small = client.get(reverse(URL), {"page_size": 5}).json()

        assert capped["count"] == 105
        assert len(capped["results"]) == 100
        assert len(default["results"]) == 25
        assert len(small["results"]) == 5

    def test_worklist_second_page(self, desk, patient):
        user, client = desk
        for _ in range(3):
            makeOrder(patient, user)

        body = client.get(reverse(URL), {"page_size": 2, "page": 2}).json()

        assert len(body["results"]) == 1
        assert body["previous"] is not None

    @pytest.mark.parametrize("role", ["Front desk", "Technologist", "Radiologist"])
    def test_worklist_role_matrix_allowed(self, desk, patient, role):
        makeOrder(patient, desk[0])
        _, client = makeStaff(role)

        assert len(assertWorklistPage(worklist(client))) == 1

    def test_worklist_role_matrix_denied(
        self, desk, api_client, create_user_and_client_for_test_case
    ):
        _, admin_client = makeStaff("Admin")
        _, no_role_client = makeStaff(None)
        _, norm_client, _ = create_user_and_client_for_test_case()

        for client in (admin_client, no_role_client, norm_client):
            assertError(worklist(client), 403, "permission_denied")
        assert worklist(api_client).status_code == 401

    def test_worklist_minimum_fields(self, desk, patient):
        user, client = desk
        makeOrder(patient, user, clinical_indication=PHI_MARKER)

        resp = worklist(client)

        row = assertWorklistPage(resp)[0]
        assert set(row) == ROW_KEYS
        assert "clinical_indication" not in row
        assert PHI_MARKER not in resp.content.decode()
        for audit_field in (
            "created_by",
            "created_by_name",
            "updated_at",
            "cancel_reason",
        ):
            assert audit_field not in row

    def test_worklist_rows_hide_birth_date(self, desk, patient):
        user, client = desk
        makeOrder(patient, user)

        row = assertWorklistPage(worklist(client))[0]

        assert "birth_date" not in row["patient"]

    def test_worklist_no_n_plus_one(self, desk, patient):
        user, client = desk

        def countQueries():
            with CaptureQueriesContext(connection) as queries:
                assertWorklistPage(worklist(client, page_size=100))
            return len(queries)

        for _ in range(5):
            makeOrder(makePatient(user), user)
        countQueries()  # warm-up: process-level caches (content types) fill once
        few = countQueries()
        for _ in range(25):
            makeOrder(makePatient(user), user)
        many = countQueries()

        assert many == few

    def test_worklist_audited(self, desk, patient):
        user, client = desk
        makeOrder(patient, user)

        worklist(client, status="scheduled,cancelled", priority="stat")

        row = assertAudited(audit_actions.WORKLIST_VIEW, actor=user)
        assert row.category == "read"
        assert row.changes == {
            "has_query": False,
            "status": ["cancelled", "scheduled"],
            "priority": "stat",
            "assigned": None,
            "from": None,
            "to": None,
            "page": 1,
        }
        assert patient.last_name not in json.dumps(row.changes)
        assert patient.mrn not in json.dumps(row.changes)


@pytest.mark.django_db
class TestWorklistSearch:
    """`q`: every word must match some column (contains, case-insensitive)."""

    @pytest.fixture
    def rows(self, desk):
        user, _ = desk
        alice = makePatient(
            user,
            first_name="Alice",
            last_name="Smithson",
            mrn="MRN-AAA111",
            birth_date=date(1962, 3, 4),
        )
        bob = makePatient(
            user,
            first_name="Bob",
            last_name="Jones",
            mrn="MRN-BBB222",
            birth_date=date(1970, 7, 21),
        )
        return {
            "stat": makeOrder(
                alice,
                user,
                date(2024, 5, 6),
                priority="stat",
                status="ready_for_read",
                accession_number="ACC-X-0001",
                ris_number="RIS-X-0001",
            ),
            "routine": makeOrder(
                bob,
                user,
                date(2023, 11, 2),
                priority="routine",
                status="scheduled",
                accession_number="ACC-X-0002",
                ris_number="RIS-X-0002",
            ),
            "urgent": makeOrder(
                bob,
                user,
                date(2024, 6, 5),  # 5 June: the day-first trap for "06/05/2024"
                priority="urgent",
                status="images_uploading",
                accession_number="ACC-X-0003",
                ris_number="RIS-X-0003",
            ),
        }

    def ids(self, client, q, **params):
        resp = worklist(client, q=q, **params)
        return {row["id"] for row in assertWorklistPage(resp)}

    def keys(self, rows, *names):
        return {str(rows[name].pk) for name in names}

    # BT1.46
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("X-0002", ["routine"]),  # accession (part)
            ("x-0001", ["stat"]),  # case-insensitive
            ("smith", ["stat"]),  # last name
            ("ALICE", ["stat"]),  # first name
            ("jones", ["routine", "urgent"]),
            ("mrn-bbb", ["routine", "urgent"]),  # MRN
            ("aa111", ["stat"]),  # contains anywhere
            ("stroke protocol", ["stat", "routine", "urgent"]),  # procedure label
            ("MRI Brain", ["stat", "routine", "urgent"]),
            ("mri_brain_stroke", ["stat", "routine", "urgent"]),  # procedure value
            ("ready for read", ["stat"]),  # status label (spaces)
            ("READY FOR READ", ["stat"]),
            ("ready to read", ["stat"]),  # Sectra display name
            ("exam begun", ["urgent"]),
            ("images uploading", ["urgent"]),
            ("scheduled", ["routine"]),
            ("stat", ["stat"]),  # priority
            ("urgent", ["urgent"]),
            ("ROUTINE", ["routine"]),
        ],
    )
    def test_each_column_is_searchable(self, desk, rows, q, expected):
        assert self.ids(desk[1], q) == self.keys(rows, *expected)

    # BT1.47
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("04/03/1962", ["stat"]),  # date of birth, 4 March (day first)
            ("04-03-1962", ["stat"]),
            ("1962-03-04", ["stat"]),
            ("4 Mar 1962", ["stat"]),
            ("March 1962", ["stat"]),
            ("1962", ["stat"]),
            ("03/04/1962", []),  # month first would be 3 April: nobody
            ("06/05/2024", ["stat"]),  # order date: 6 May, not 5 June
            ("05/06/2024", ["urgent"]),
            ("6 May 2024", ["stat"]),
            ("May 2024", ["stat"]),
            ("June 2024", ["urgent"]),
            ("2023", ["routine"]),
            ("02/11/2023", ["routine"]),
            ("31/02/1962", []),  # not a date: plain text, matches nothing
        ],
    )
    def test_dates_match_birth_date_and_order_date_day_first(
        self, desk, rows, q, expected
    ):
        assert self.ids(desk[1], q) == self.keys(rows, *expected)

    # BT1.48
    @pytest.mark.parametrize(
        "q,expected",
        [
            ("alice 1962", ["stat"]),
            ("1962 alice", ["stat"]),  # word order does not matter
            ("alice 1970", []),
            ("jones scheduled", ["routine"]),
            ("jones urgent", ["urgent"]),
            ("bob stat", []),  # Bob has no STAT order
            ("smithson ready for read stat", ["stat"]),
            ("smithson scheduled", []),
            ("jones 04/03/1962", []),
            ("jones   2023", ["routine"]),  # extra spaces
        ],
    )
    def test_every_word_must_match_some_column(self, desk, rows, q, expected):
        assert self.ids(desk[1], q) == self.keys(rows, *expected)

    # BT1.49
    def test_search_combines_with_the_existing_filters(self, desk, rows):
        _, client = desk

        assert self.ids(client, "jones", status="scheduled") == self.keys(
            rows, "routine"
        )
        assert self.ids(client, "jones", status="ready_for_read") == set()
        assert self.ids(client, "stroke", priority="stat") == self.keys(rows, "stat")
        assert self.ids(
            client, "stroke", **{"from": "2024-01-01", "to": "2024-05-31"}
        ) == self.keys(rows, "stat")
        assert self.ids(client, "jones", status="scheduled,images_uploading") == (
            self.keys(rows, "routine", "urgent")
        )

    # BT1.50
    def test_search_keeps_the_worklist_order_and_paging(self, desk, rows):
        _, client = desk

        body = worklist(client, q="stroke", page_size=2).json()

        assert body["count"] == 3 and len(body["results"]) == 2
        assert [r["id"] for r in body["results"]] == [
            str(rows["stat"].pk),
            str(rows["urgent"].pk),
        ]
        assert body["next"] is not None

    # BT1.51
    def test_search_rows_keep_the_minimum_necessary_shape(self, desk, rows):
        data = assertWorklistPage(worklist(desk[1], q="alice"))

        assert set(data[0]) == ROW_KEYS
        text = json.dumps(data)
        assert "birth_date" not in text and "indication" not in text

    # BT1.52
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
            ("a" * 80 + " b", False),
        ],
    )
    def test_length_rules_are_2_to_80_after_trimming(self, desk, rows, q, ok):
        resp = worklist(desk[1], q=q)

        if ok:
            assertWorklistPage(resp)
        else:
            assertValidationError(resp, "q")

    # BT1.53
    def test_empty_q_means_no_search(self, desk, rows):
        assert len(assertWorklistPage(worklist(desk[1], q=""))) == 3

    # BT1.54
    @pytest.mark.parametrize(
        "q",
        [
            "%%",
            "__",
            "%_",
            "' OR '1'='1",
            "1; DROP TABLE app_ris_order;--",
            '" OR ""="',
            "a\\",
            "\\\\",
            "ab\x00cd",
            "ünï😀",
            "<script>alert(1)</script>",
            "{{7*7}} ${7*7}",
            "$(id) `id`",
            "a" * 80,
            "‮rtl ​zero",
            "..%2f..%2f",
        ],
    )
    def test_injection_strings_are_inert_never_a_500(self, desk, rows, q):
        resp = worklist(desk[1], q=q)

        assert resp.status_code in (200, 422), resp.content
        if resp.status_code == 200:
            assert assertWorklistPage(resp) == []  # a literal never matches everything
        assert Order.objects.count() == 3

    # BT1.55
    def test_search_audit_has_the_flag_but_never_the_text(self, desk, rows):
        user, client = desk

        worklist(client, q="Smithson")

        row = assertAudited(audit_actions.WORKLIST_VIEW, actor=user)
        assert row.changes["has_query"] is True
        assert set(row.changes) == {
            "has_query",
            "status",
            "priority",
            "assigned",
            "from",
            "to",
            "page",
        }
        dumped = f"{row.changes} {row.target_repr} {row.user_agent}"
        assert "mithson" not in dumped.lower()

    # BT1.56
    def test_search_text_is_not_logged(self, desk, rows, caplog):
        with caplog.at_level(logging.DEBUG):
            worklist(desk[1], q=PHI_MARKER)

        assert PHI_MARKER not in caplog.text

    # BT1.57
    def test_search_text_is_not_echoed_in_the_validation_error(self, desk):
        resp = worklist(desk[1], q="x" + PHI_MARKER * 10)  # > 80 characters

        assertValidationError(resp, "q")
        assert PHI_MARKER not in resp.content.decode()

    # BT1.58
    def test_search_query_count_does_not_grow_with_rows(self, desk, patient):
        user, client = desk

        def countQueries():
            with CaptureQueriesContext(connection) as queries:
                assertWorklistPage(worklist(client, q="patient"))
            return len(queries)

        makeOrder(patient, user)
        countQueries()  # warm-up
        few = countQueries()
        for _ in range(15):
            makeOrder(patient, user)

        assert countQueries() == few

    # BT1.59
    def test_search_cannot_get_past_the_role_gate(self, rows, api_client):
        _, no_role = makeStaff(None)

        assertError(worklist(no_role, q="jones"), 403, "permission_denied")
        assert worklist(api_client, q="jones").status_code == 401
