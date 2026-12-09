import json
import logging

import pytest
from django.urls import reverse

from app_audit.models import AuditLog
from app_ris.test_utils import PHI_MARKER, makeStaff

MRN = "MRN-ZZ9001"
INDICATION = f"{PHI_MARKER} indication text"
REASON = f"{PHI_MARKER} cancel reason"
SEARCH = f"{PHI_MARKER[:6]}"


@pytest.mark.django_db
def test_no_phi_in_any_audit_row_or_log(caplog):
    """Full desk workflow with marker values; none may reach audit rows or logs."""
    _, client = makeStaff("Front desk")
    _, tech = makeStaff("Technologist")

    with caplog.at_level(logging.DEBUG):
        patient = client.post(
            reverse("app_ris:v1:admin-patient-list"),
            {
                "mrn": MRN,
                "first_name": PHI_MARKER,
                "last_name": PHI_MARKER,
                "birth_date": "1971-02-03",
                "sex": "M",
            },
            format="json",
        ).json()["data"]
        patient_url = reverse(
            "app_ris:v1:admin-patient-detail", kwargs={"pk": patient["id"]}
        )
        client.patch(
            patient_url,
            {"first_name": PHI_MARKER + "2", "mrn": MRN + "X"},
            format="json",
        )
        client.get(patient_url)
        client.get(reverse("app_ris:v1:admin-patient-list"), {"q": SEARCH})
        client.get(reverse("app_ris:v1:admin-patient-list"), {"q": MRN + "X"})
        order = client.post(
            reverse("app_ris:v1:admin-order-create"),
            {
                "patient_id": patient["id"],
                "priority": "stat",
                "clinical_indication": INDICATION,
                "referring_physician": "Dr. Test",
            },
            format="json",
        ).json()["data"]
        tech.get(reverse("app_ris:v1:admin-order-detail", kwargs={"pk": order["id"]}))
        tech.get(
            reverse("app_ris:v1:admin-worklist"), {"status": "scheduled", "q": SEARCH}
        )
        client.post(
            reverse("app_ris:v1:admin-order-cancel", kwargs={"pk": order["id"]}),
            {"reason": REASON, "version": 1},
            format="json",
        )

    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "patient.create",
        "patient.update",
        "patient.view",
        "patient.search",
        "order.create",
        "order.view",
        "order.cancel",
        "worklist.view",
    } <= actions
    needles = [PHI_MARKER, MRN, INDICATION, REASON, SEARCH, "1971-02-03"]
    for row in AuditLog.objects.all():
        blob = f"{row.target_repr} {json.dumps(row.changes)} {row.actor_email} {row.user_agent}"
        for needle in needles:
            assert needle not in blob, (row.action, needle)
    for needle in needles[:5]:
        assert needle not in caplog.text, needle


@pytest.mark.django_db
def test_no_accession_number_in_order_audit_rows():
    user, client = makeStaff("Front desk")
    from app_ris.test_utils import makePatient

    patient = makePatient(user)
    order = client.post(
        reverse("app_ris:v1:admin-order-create"),
        {
            "patient_id": str(patient.pk),
            "priority": "stat",
            "clinical_indication": "Synthetic",
            "referring_physician": "Dr. Test",
        },
        format="json",
    ).json()["data"]

    for row in AuditLog.objects.filter(action="order.create"):
        assert order["accession_number"] not in row.target_repr
