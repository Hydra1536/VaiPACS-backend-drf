"""PATCH orders/<id> (priority, reading physician) and the worklist counts
(phase 7, BT7.x). Synthetic data only."""

import uuid

import pytest
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNoSecretInAudit
from app_ris.enums import OrderStatusEnum
from app_ris.models import Order
from app_ris.test_utils import (
    PHI_MARKER,
    assertWorklistPage,
    makeOrder,
    makePatient,
    makeStaff,
)
from utils_common.test_utils import assertError, assertSuccess, assertValidationError

WORKLIST = "app_ris:v1:admin-worklist"
ZERO_COUNTS = dict.fromkeys(
    ("stat", "urgent", "ready_to_read", "assigned_to_me", "final"), 0
)


def url(pk):
    return reverse("app_ris:v1:admin-order-detail", kwargs={"pk": pk})


@pytest.fixture
def desk(db):
    return makeStaff("Front desk")


@pytest.fixture
def reader(db):
    return makeStaff("Radiologist")


@pytest.fixture
def order(desk):
    return makeOrder(makePatient(desk[0]), desk[0])


def patch(client, order, **body):
    body.setdefault("version", order.version)
    return client.patch(url(order.pk), body, format="json")


@pytest.mark.django_db
class TestPriority:
    # BT7.40
    def test_desk_changes_priority_and_version_bumps(self, desk, order):
        data = assertSuccess(patch(desk[1], order, priority="stat"))

        order.refresh_from_db()
        assert order.priority == "stat" and order.version == 2
        assert data["priority"] == "stat" and data["version"] == 2
        row = assertAudited(audit_actions.ORDER_UPDATE, actor=desk[0], target=order)
        assert row.changes == {"priority": ["routine", "stat"]}

    # BT7.41
    @pytest.mark.parametrize(
        "status,ok",
        [
            ("scheduled", True),
            ("images_uploading", True),
            ("ready_for_read", True),
            ("reported", False),
            ("dispatched", False),
            ("cancelled", False),
        ],
    )
    def test_priority_only_while_the_order_is_open(self, desk, status, ok):
        order = makeOrder(makePatient(desk[0]), desk[0], status=status)

        resp = patch(desk[1], order, priority="urgent")

        if ok:
            assertSuccess(resp)
        else:
            assertError(resp, 409, "priority_locked")
            order.refresh_from_db()
            assert order.priority == "routine" and order.version == 1

    # BT7.42
    def test_same_priority_is_a_no_op_without_version_bump_or_audit(self, desk, order):
        data = assertSuccess(patch(desk[1], order, priority="routine"))

        assert data["version"] == 1
        assert not AuditLog.objects.filter(action=audit_actions.ORDER_UPDATE).exists()

    # BT7.43
    def test_same_priority_on_a_closed_order_is_not_locked(self, desk):
        order = makeOrder(makePatient(desk[0]), desk[0], status="reported")

        assertSuccess(patch(desk[1], order, priority="routine"))

    # BT7.44
    @pytest.mark.parametrize("version", [0, 1, 3])
    def test_stale_or_invalid_version(self, desk, order, version):
        Order.objects.filter(pk=order.pk).update(version=2)

        resp = desk[1].patch(
            url(order.pk), {"priority": "stat", "version": version}, format="json"
        )

        if version == 0:
            assertValidationError(resp, "version")
        else:
            assertError(resp, 409, "edit_conflict")
        assert Order.objects.get(pk=order.pk).priority == "routine"

    # BT7.45
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"version": 1},
            {"priority": "stat"},
            {"priority": "critical", "version": 1},
            {"priority": None, "version": 1},
            {"priority": ["stat"], "version": 1},
            {"priority": "stat", "version": "x"},
            {"priority": "stat", "version": None},
            {"priority": "stat", "version": 1.5},
        ],
    )
    def test_invalid_bodies_are_422(self, desk, order, body):
        resp = desk[1].patch(url(order.pk), body, format="json")

        assert resp.status_code == 422
        assert Order.objects.get(pk=order.pk).version == 1

    # BT7.46
    def test_mass_assignment_is_ignored(self, desk, order):
        other = makePatient(desk[0])

        resp = patch(
            desk[1],
            order,
            priority="urgent",
            status="reported",
            patient_id=str(other.pk),
            accession_number="HACK-1",
            ris_number="HACK-2",
            created_by=desk[0].pk,
            id=str(uuid.uuid4()),
        )

        assertSuccess(resp)
        fresh = Order.objects.get(pk=order.pk)
        assert fresh.status == OrderStatusEnum.SCHEDULED.value
        assert fresh.patient_id == order.patient_id
        assert fresh.accession_number == order.accession_number
        assert fresh.ris_number == order.ris_number

    # BT7.47
    def test_unknown_order_and_bad_path_are_404(self, desk):
        resp = desk[1].patch(
            url(uuid.uuid4()), {"priority": "stat", "version": 1}, format="json"
        )

        assertError(resp, 404, "not_found")
        bad = desk[1].patch("/ris/v1/admin/orders/..%2fx", {}, format="json")
        assert bad.status_code == 404

    # BT7.49
    def test_second_patch_with_the_same_version_is_a_conflict(self, desk, order):
        assertSuccess(patch(desk[1], order, priority="urgent"))

        resp = patch(desk[1], order, priority="stat")  # same, now stale, version

        assertError(resp, 409, "edit_conflict")
        assert Order.objects.get(pk=order.pk).priority == "urgent"


@pytest.mark.django_db
class TestAssign:
    # BT7.50
    def test_radiologist_assigns_a_radiologist(self, reader, order):
        data = assertSuccess(patch(reader[1], order, assigned_to=reader[0].pk))

        order.refresh_from_db()
        assert order.assigned_to == reader[0] and order.version == 2
        assert data["reading_physician"]["id"] == reader[0].pk
        row = assertAudited(audit_actions.ORDER_UPDATE, actor=reader[0], target=order)
        assert row.changes == {"assigned_to": [None, reader[0].pk]}

    # BT7.51
    def test_audit_holds_user_ids_only_no_names(self, reader, order):
        patch(reader[1], order, assigned_to=reader[0].pk)

        assertNoSecretInAudit(order.patient.last_name, order.patient.mrn)
        row = AuditLog.objects.get(action=audit_actions.ORDER_UPDATE)
        assert str(row.changes) == str({"assigned_to": [None, reader[0].pk]})

    # BT7.52
    def test_null_unassigns(self, reader, order):
        Order.objects.filter(pk=order.pk).update(assigned_to=reader[0])
        order.refresh_from_db()

        data = assertSuccess(patch(reader[1], order, assigned_to=None))

        assert data["reading_physician"] is None
        assert Order.objects.get(pk=order.pk).assigned_to is None
        row = assertAudited(audit_actions.ORDER_UPDATE)
        assert row.changes == {"assigned_to": [reader[0].pk, None]}

    # BT7.53
    def test_unassign_when_already_unassigned_is_a_no_op(self, reader, order):
        data = assertSuccess(patch(reader[1], order, assigned_to=None))

        assert data["version"] == 1

    # BT7.54
    @pytest.mark.parametrize("role", ["Technologist", "Front desk", "Admin"])
    def test_assignee_must_hold_the_sign_permission(self, reader, order, role):
        other = makeStaff(role)[0]

        resp = patch(reader[1], order, assigned_to=other.pk)

        assertValidationError(resp, "assigned_to")
        assert Order.objects.get(pk=order.pk).assigned_to is None

    # BT7.55
    def test_inactive_radiologist_and_unknown_user_are_422(self, reader, order):
        gone = makeStaff("Radiologist", is_active=False)[0]

        for target in (gone.pk, 999999999):
            resp = patch(reader[1], order, assigned_to=target)
            assertValidationError(resp, "assigned_to")

    # BT7.56
    def test_non_staff_user_is_not_a_reader(
        self, reader, order, create_user_and_client_for_test_case
    ):
        norm, _, _ = create_user_and_client_for_test_case()

        resp = patch(reader[1], order, assigned_to=norm.pk)

        assertValidationError(resp, "assigned_to")

    # BT7.57
    @pytest.mark.parametrize("value", ["abc", [1], {"a": 1}, 1.5, True])
    def test_assigned_to_wrong_types_are_422_never_500(self, reader, order, value):
        assert patch(reader[1], order, assigned_to=value).status_code == 422

    # BT7.58
    def test_assigning_a_closed_order_is_allowed(self, reader, desk):
        order = makeOrder(makePatient(desk[0]), desk[0], status="reported")

        assertSuccess(patch(reader[1], order, assigned_to=reader[0].pk))

    # BT7.59
    def test_stale_version_on_assign_is_409(self, reader, order):
        Order.objects.filter(pk=order.pk).update(version=5)

        resp = patch(reader[1], order, assigned_to=reader[0].pk)

        assertError(resp, 409, "edit_conflict")


@pytest.mark.django_db
class TestPatchPermissions:
    # BT7.60 (2026-12-04: Front desk and Technologist assign after the import)
    @pytest.mark.parametrize("role", ["Front desk", "Technologist"])
    def test_desk_and_tech_can_assign(self, reader, order, role):
        resp = patch(makeStaff(role)[1], order, assigned_to=reader[0].pk)

        assert assertSuccess(resp)["reading_physician"]["id"] == reader[0].pk
        assert Order.objects.get(pk=order.pk).assigned_to_id == reader[0].pk

    # BT7.61 (2026-12-04: the radiologist holds change_order for priority)
    def test_radiologist_can_change_priority(self, reader, order):
        assertSuccess(patch(reader[1], order, priority="stat"))

        assert Order.objects.get(pk=order.pk).priority == "stat"

    # BT7.62
    def test_mixed_body_without_both_perms_changes_nothing(self, reader, order):
        tech = makeStaff("Technologist")  # assign_order but not change_order
        resp = patch(tech[1], order, priority="stat", assigned_to=reader[0].pk)

        assert resp.status_code == 403
        fresh = Order.objects.get(pk=order.pk)
        assert (fresh.priority, fresh.assigned_to, fresh.version) == (
            "routine",
            None,
            1,
        )

    # BT7.63
    @pytest.mark.parametrize("role", ["Technologist", "Admin"])
    def test_other_roles_are_denied(self, order, role):
        assert patch(makeStaff(role)[1], order, priority="stat").status_code == 403

    # BT7.64
    def test_anonymous_and_norm_user(
        self, api_client, order, create_user_and_client_for_test_case
    ):
        assert patch(api_client, order, priority="stat").status_code == 401
        _, client, _ = create_user_and_client_for_test_case()
        assert patch(client, order, priority="stat").status_code == 403
        assert Order.objects.get(pk=order.pk).priority == "routine"

    # BT7.65
    def test_put_and_delete_are_405(self, desk, order):
        assert desk[1].put(url(order.pk), {}, format="json").status_code == 405
        assert desk[1].delete(url(order.pk)).status_code == 405
        assert Order.objects.filter(pk=order.pk).exists()

    # BT7.66
    def test_patch_response_carries_no_birth_date(self, desk, order):
        resp = patch(desk[1], order, priority="stat")

        assertSuccess(resp)
        assert "1980-05-17" not in resp.content.decode()
        assert PHI_MARKER not in resp.content.decode()


@pytest.mark.django_db
class TestWorklistCountsAndFilters:
    @pytest.fixture
    def rows(self, desk, reader):
        patient = makePatient(desk[0], last_name="Alpha")
        other = makePatient(desk[0], last_name="Beta")
        second = makeStaff("Radiologist")[0]
        me = reader[0]
        return {
            "stat": makeOrder(patient, desk[0], priority="stat", assigned_to=me),
            "urgent": makeOrder(patient, desk[0], priority="urgent", assigned_to=me),
            "ready": makeOrder(
                other, desk[0], status="ready_for_read", assigned_to=second
            ),
            "final": makeOrder(other, desk[0], status="reported"),
        }

    # BT7.70
    def test_counts_ignore_status_priority_and_assigned_filters(self, reader, rows):
        full = reader[1].get(reverse(WORKLIST))
        assert len(assertWorklistPage(full)) == 4
        counts = full.json()["counts"]

        for params in (
            {"status": "reported"},
            {"priority": "stat"},
            {"assigned": "me"},
        ):
            resp = reader[1].get(reverse(WORKLIST), params)
            assertWorklistPage(resp)
            assert resp.json()["counts"] == counts

    # BT7.71
    def test_counts_values(self, reader, rows):
        counts = reader[1].get(reverse(WORKLIST)).json()["counts"]

        assert counts == {
            "stat": 1,
            "urgent": 1,
            "ready_to_read": 1,
            "assigned_to_me": 2,
            "final": 1,
        }

    # BT7.72
    def test_counts_respect_q(self, reader, rows):
        counts = reader[1].get(reverse(WORKLIST), {"q": "alpha"}).json()["counts"]

        assert counts == {
            "stat": 1,
            "urgent": 1,
            "ready_to_read": 0,
            "assigned_to_me": 2,
            "final": 0,
        }

    # BT7.73
    def test_counts_respect_from(self, reader, rows):
        resp = reader[1].get(reverse(WORKLIST), {"from": "2999-01-01"})

        assert resp.json()["counts"] == ZERO_COUNTS

    # BT7.74
    def test_assigned_me_lists_only_my_orders(self, reader, rows):
        resp = reader[1].get(reverse(WORKLIST), {"assigned": "me"})

        ids = {r["id"] for r in assertWorklistPage(resp)}
        assert ids == {str(rows["stat"].pk), str(rows["urgent"].pk)}

    # BT7.75
    @pytest.mark.parametrize("value", ["you", "ME", "1", "", "me;x"])
    def test_other_assigned_values_never_500(self, reader, rows, value):
        resp = reader[1].get(reverse(WORKLIST), {"assigned": value})

        assert resp.status_code in (200, 422)

    # BT7.76
    def test_counts_exclude_soft_deleted_patients(self, reader, rows):
        rows["stat"].patient.deleted_at = timezone.now()
        rows["stat"].patient.save(update_fields=["deleted_at"])

        counts = reader[1].get(reverse(WORKLIST)).json()["counts"]

        assert counts["stat"] == 0 and counts["urgent"] == 0 and counts["final"] == 1

    # BT7.77
    @pytest.mark.parametrize(
        "q,label", [("final", "Final"), ("ready to read", "Ready to read")]
    )
    def test_status_label_is_searchable(self, reader, rows, q, label):
        results = assertWorklistPage(reader[1].get(reverse(WORKLIST), {"q": q}))

        assert [r["status_label"] for r in results] == [label]

    # BT7.78
    def test_row_shows_the_assignee_for_the_chip(self, reader, rows):
        results = assertWorklistPage(
            reader[1].get(reverse(WORKLIST), {"assigned": "me"})
        )

        assert all(r["reading_physician"]["id"] == reader[0].pk for r in results)
