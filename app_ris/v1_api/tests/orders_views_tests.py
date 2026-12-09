import json
import re
import uuid
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNotAudited
from app_ris.enums import OrderStatusEnum
from app_ris.models import Order
from app_ris.signals import order_created
from app_ris.test_utils import PHI_MARKER, makeOrder, makePatient, makeStaff
from utils_common.test_utils import assertError, assertSuccess, assertValidationError

CREATE_URL = "app_ris:v1:admin-order-create"
DETAIL_URL = "app_ris:v1:admin-order-detail"
CANCEL_URL = "app_ris:v1:admin-order-cancel"


def orderBody(patient, **overrides):
    body = {
        "patient_id": str(patient.pk),
        "priority": "urgent",
        "clinical_indication": "Synthetic: sudden weakness, r/o infarct",
        "referring_physician": "Dr. Test",
    }
    body.update(overrides)
    return body


def detailUrl(pk):
    return reverse(DETAIL_URL, kwargs={"pk": pk})


def cancelUrl(pk):
    return reverse(CANCEL_URL, kwargs={"pk": pk})


@pytest.fixture
def desk(db):
    return makeStaff("Front desk", email="desk@example.com")


@pytest.fixture
def patient(desk):
    return makePatient(desk[0])


@pytest.mark.django_db
class TestCreateOrder:
    def test_create_order(self, desk, patient):
        user, client = desk

        resp = client.post(reverse(CREATE_URL), orderBody(patient), format="json")

        data = assertSuccess(resp, 201)
        order = Order.objects.get()
        assert re.fullmatch(
            rf"ACC-{timezone.localdate():%Y%m%d}-0001", data["accession_number"]
        )
        assert data["status"] == "scheduled"
        assert data["version"] == 1
        assert data["id"] == str(order.pk)
        assert data["patient"]["id"] == str(patient.pk)
        assert order.created_by == user
        row = assertAudited(audit_actions.ORDER_CREATE, actor=user, target=order)
        assert row.category == "write"

    def test_create_order_accession_increments(self, desk, patient):
        _, client = desk

        first = assertSuccess(
            client.post(reverse(CREATE_URL), orderBody(patient), format="json"), 201
        )
        second = assertSuccess(
            client.post(reverse(CREATE_URL), orderBody(patient), format="json"), 201
        )

        assert first["accession_number"].endswith("-0001")
        assert second["accession_number"].endswith("-0002")

    def test_create_order_mass_assignment(self, desk, patient):
        user, client = desk

        resp = client.post(
            reverse(CREATE_URL),
            orderBody(
                patient,
                status="reported",
                version=99,
                accession_number="ACC-HACK",
                created_by=12345,
                cancel_reason="x",
            ),
            format="json",
        )

        assertSuccess(resp, 201)
        order = Order.objects.get()
        assert order.status == "scheduled"
        assert order.version == 1
        assert order.accession_number != "ACC-HACK"
        assert order.created_by == user
        assert order.cancel_reason is None

    def test_create_order_idempotent(self, desk, patient):
        _, client = desk
        headers = {"HTTP_IDEMPOTENCY_KEY": "key-0001"}

        first = client.post(
            reverse(CREATE_URL), orderBody(patient), format="json", **headers
        )
        second = client.post(
            reverse(CREATE_URL), orderBody(patient), format="json", **headers
        )

        first_data = assertSuccess(first, 201)
        second_data = assertSuccess(second, 200)
        assert second_data["id"] == first_data["id"]
        assert second_data["accession_number"] == first_data["accession_number"]
        assert Order.objects.count() == 1
        assert AuditLog.objects.filter(action=audit_actions.ORDER_CREATE).count() == 1

    def test_create_order_new_key_new_order(self, desk, patient):
        _, client = desk

        client.post(
            reverse(CREATE_URL),
            orderBody(patient),
            format="json",
            HTTP_IDEMPOTENCY_KEY="a",
        )
        client.post(
            reverse(CREATE_URL),
            orderBody(patient),
            format="json",
            HTTP_IDEMPOTENCY_KEY="b",
        )

        assert Order.objects.count() == 2

    def test_create_order_idempotency_key_is_per_user(self, desk, patient):
        _, client = desk
        _, other_client = makeStaff("Front desk")
        key = {"HTTP_IDEMPOTENCY_KEY": "shared-key"}

        client.post(reverse(CREATE_URL), orderBody(patient), format="json", **key)
        resp = other_client.post(
            reverse(CREATE_URL), orderBody(patient), format="json", **key
        )

        assertSuccess(resp, 201)
        assert Order.objects.count() == 2

    def test_create_order_idempotency_oversized_key_is_safe(self, desk, patient):
        _, client = desk

        resp = client.post(
            reverse(CREATE_URL),
            orderBody(patient),
            format="json",
            HTTP_IDEMPOTENCY_KEY="k" * 5000,
        )

        assertSuccess(resp, 201)

    def test_create_order_idempotency_conflict(self, desk, patient):
        _, client = desk
        headers = {"HTTP_IDEMPOTENCY_KEY": "key-conflict"}
        client.post(reverse(CREATE_URL), orderBody(patient), format="json", **headers)

        resp = client.post(
            reverse(CREATE_URL),
            orderBody(patient, priority="stat"),
            format="json",
            **headers,
        )

        assertError(resp, 409, "idempotency_conflict")

    def test_create_order_invalid(self, desk, patient):
        _, client = desk
        deleted = makePatient(desk[0], deleted_at=timezone.now())
        url = reverse(CREATE_URL)

        assertValidationError(
            client.post(url, orderBody(patient, priority="critical"), format="json"),
            "priority",
        )
        assertValidationError(
            client.post(
                url, orderBody(patient, patient_id=str(uuid.uuid4())), format="json"
            ),
            "patient_id",
        )
        assertValidationError(
            client.post(
                url, orderBody(patient, patient_id=str(deleted.pk)), format="json"
            ),
            "patient_id",
        )
        assertValidationError(
            client.post(
                url, orderBody(patient, patient_id="not-a-uuid"), format="json"
            ),
            "patient_id",
        )
        assertValidationError(
            client.post(
                url, orderBody(patient, clinical_indication="A" * 1001), format="json"
            ),
            "clinical_indication",
        )
        assertValidationError(
            client.post(
                url, orderBody(patient, referring_physician="A" * 121), format="json"
            ),
            "referring_physician",
        )
        assertValidationError(
            client.post(url, {}, format="json"),
            "patient_id",
            "priority",
            "clinical_indication",
            "referring_physician",
        )
        assert Order.objects.count() == 0

    def test_create_order_indication_boundary(self, desk, patient):
        _, client = desk

        resp = client.post(
            reverse(CREATE_URL),
            orderBody(patient, clinical_indication="A" * 1000),
            format="json",
        )

        assertSuccess(resp, 201)

    def test_create_order_indication_stored_inert(self, desk, patient):
        _, client = desk
        text = "<img src=x onerror=alert(1)> '; DROP TABLE app_ris_order;--"

        resp = client.post(
            reverse(CREATE_URL),
            orderBody(patient, clinical_indication=text),
            format="json",
        )

        assert assertSuccess(resp, 201)["clinical_indication"] == text

    def test_order_created_signal(
        self, desk, patient, django_capture_on_commit_callbacks
    ):
        _, client = desk
        receiver = mock.Mock()
        order_created.connect(receiver, weak=False)
        try:
            with django_capture_on_commit_callbacks(execute=False):
                resp = client.post(
                    reverse(CREATE_URL), orderBody(patient), format="json"
                )
                assertSuccess(resp, 201)
                receiver.assert_called_once()  # inside the transaction, not on commit
        finally:
            order_created.disconnect(receiver)

        order = Order.objects.get()
        assert receiver.call_args.kwargs["order_id"] == order.pk
        assert receiver.call_args.kwargs["order"] == order
        assert receiver.call_args.kwargs["sender"] is Order

    def test_order_rolled_back_when_receiver_fails(self, desk, patient):
        _, client = desk
        receiver = mock.Mock(side_effect=RuntimeError("study create failed"))
        order_created.connect(receiver, weak=False)
        try:
            # the global exception middleware turns the crash into a 500 response
            resp = client.post(reverse(CREATE_URL), orderBody(patient), format="json")
        finally:
            order_created.disconnect(receiver)

        assert resp.status_code == 500

        assert not Order.objects.exists()  # never an order without its study


@pytest.mark.django_db
class TestOrderDetail:
    def test_get_order_audited(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        data = assertSuccess(client.get(detailUrl(order.pk)))

        assert data["id"] == str(order.pk)
        assert data["clinical_indication"] == order.clinical_indication
        row = assertAudited(audit_actions.ORDER_VIEW, actor=user, target=order)
        assert row.category == "read"
        assert order.clinical_indication not in json.dumps(row.changes)

    def test_order_not_found(self, desk):
        _, client = desk

        assertError(client.get(detailUrl(uuid.uuid4())), 404, "not_found")
        assertError(client.get("/ris/v1/admin/orders/not-a-uuid"), 404, "not_found")
        assertNotAudited(audit_actions.ORDER_VIEW)

    @pytest.mark.parametrize("role", ["Technologist", "Radiologist"])
    def test_order_view_allowed_for_read_roles(self, desk, patient, role):
        order = makeOrder(patient, desk[0])
        _, client = makeStaff(role)

        assertSuccess(client.get(detailUrl(order.pk)))

    def test_order_view_admin_denied(self, desk, patient):
        order = makeOrder(patient, desk[0])
        _, client = makeStaff("Admin")

        assertError(client.get(detailUrl(order.pk)), 403, "permission_denied")


@pytest.mark.django_db
class TestCancelOrder:
    def test_cancel_order(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        resp = client.post(
            cancelUrl(order.pk),
            {"reason": "Patient declined", "version": 1},
            format="json",
        )

        data = assertSuccess(resp)
        order.refresh_from_db()
        assert data["status"] == "cancelled"
        assert data["version"] == 2
        assert order.status == OrderStatusEnum.CANCELLED.value
        assert order.cancel_reason == "Patient declined"
        assert order.version == 2
        row = assertAudited(audit_actions.ORDER_CANCEL, actor=user, target=order)
        assert row.changes == {"status": ["scheduled", "cancelled"]}

    def test_cancel_order_reason_not_in_audit(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        client.post(
            cancelUrl(order.pk), {"reason": PHI_MARKER, "version": 1}, format="json"
        )

        for row in AuditLog.objects.all():
            assert PHI_MARKER not in f"{row.target_repr} {json.dumps(row.changes)}"

    def test_cancel_order_no_reason(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        for body in (
            {"version": 1},
            {"reason": "", "version": 1},
            {"reason": "A" * 201, "version": 1},
        ):
            assertValidationError(
                client.post(cancelUrl(order.pk), body, format="json"), "reason"
            )
        order.refresh_from_db()
        assert order.status == "scheduled"
        assertNotAudited(audit_actions.ORDER_CANCEL)

    @pytest.mark.parametrize("version", [0, -1, "abc", None])
    def test_cancel_order_bad_version(self, desk, patient, version):
        user, client = desk
        order = makeOrder(patient, user)

        resp = client.post(
            cancelUrl(order.pk), {"reason": "x", "version": version}, format="json"
        )

        assertValidationError(resp, "version")

    def test_cancel_order_reason_boundary(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        resp = client.post(
            cancelUrl(order.pk), {"reason": "A" * 200, "version": 1}, format="json"
        )

        assertSuccess(resp)

    def test_cancel_order_twice(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)
        client.post(cancelUrl(order.pk), {"reason": "x", "version": 1}, format="json")

        resp = client.post(
            cancelUrl(order.pk), {"reason": "x", "version": 2}, format="json"
        )

        assertError(resp, 409, "order_not_cancellable")
        order.refresh_from_db()
        assert order.version == 2

    @pytest.mark.parametrize("status", ["ready_for_read", "reported", "dispatched"])
    def test_cancel_order_not_scheduled(self, desk, patient, status):
        user, client = desk
        order = makeOrder(patient, user, status=status)

        resp = client.post(
            cancelUrl(order.pk), {"reason": "x", "version": 1}, format="json"
        )

        assertError(resp, 409, "order_not_cancellable")

    def test_cancel_order_stale_version(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user, version=2)

        resp = client.post(
            cancelUrl(order.pk), {"reason": "x", "version": 1}, format="json"
        )

        assertError(resp, 409, "edit_conflict")
        order.refresh_from_db()
        assert order.status == "scheduled"
        assertNotAudited(audit_actions.ORDER_CANCEL)

    def test_cancel_order_mass_assignment(self, desk, patient):
        user, client = desk
        order = makeOrder(patient, user)

        client.post(
            cancelUrl(order.pk),
            {
                "reason": "x",
                "version": 1,
                "status": "reported",
                "priority": "stat",
                "version_bump": 9,
            },
            format="json",
        )

        order.refresh_from_db()
        assert order.status == "cancelled"
        assert order.priority == "routine"

    def test_cancel_order_unknown_uuid(self, desk):
        _, client = desk

        resp = client.post(
            cancelUrl(uuid.uuid4()), {"reason": "x", "version": 1}, format="json"
        )

        assertError(resp, 404, "not_found")


@pytest.mark.django_db
class TestOrderAuthMatrix:
    # the radiologist may not place orders; it holds change_order for priority,
    # which also opens cancel (see test_radiologist_cannot_place_an_order)
    @pytest.mark.parametrize("role", ["Technologist", "Admin"])
    def test_order_role_matrix_denied(self, desk, patient, role):
        order = makeOrder(patient, desk[0])
        _, client = makeStaff(role)

        create = client.post(reverse(CREATE_URL), orderBody(patient), format="json")
        cancel = client.post(
            cancelUrl(order.pk), {"reason": "x", "version": 1}, format="json"
        )

        assertError(create, 403, "permission_denied")
        assertError(cancel, 403, "permission_denied")
        order.refresh_from_db()
        assert order.status == "scheduled"
        assert Order.objects.count() == 1

    def test_radiologist_cannot_place_an_order(self, patient):
        _, client = makeStaff("Radiologist")

        create = client.post(reverse(CREATE_URL), orderBody(patient), format="json")

        assertError(create, 403, "permission_denied")
        assert not Order.objects.exists()

    def test_order_role_matrix_anonymous(self, desk, patient, api_client):
        order = makeOrder(patient, desk[0])

        for resp in (
            api_client.post(reverse(CREATE_URL), orderBody(patient), format="json"),
            api_client.get(detailUrl(order.pk)),
            api_client.post(
                cancelUrl(order.pk), {"reason": "x", "version": 1}, format="json"
            ),
        ):
            assert resp.status_code == 401, resp.content
        assert Order.objects.count() == 1

    def test_order_role_matrix_norm_user(
        self, desk, patient, create_user_and_client_for_test_case
    ):
        _, client, _ = create_user_and_client_for_test_case()

        resp = client.post(reverse(CREATE_URL), orderBody(patient), format="json")

        assertError(resp, 403, "permission_denied")
