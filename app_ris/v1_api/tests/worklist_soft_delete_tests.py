"""The worklist leaves out the orders of a soft-deleted patient (and brings them back
when restored). Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils import timezone

from app_ris.test_utils import (
    assertWorklistPage,
    makeOrder,
    makePatient,
    makeStaff,
)

URL = "app_ris:v1:admin-worklist"


@pytest.fixture
def desk(db):
    return makeStaff("Front desk", email="desk-sd@example.com")


def ids(client, **params):
    return {row["id"] for row in assertWorklistPage(client.get(reverse(URL), params))}


@pytest.mark.django_db
class TestWorklistSoftDelete:
    def test_orders_of_a_soft_deleted_patient_are_excluded(self, desk):
        user, client = desk
        kept = makeOrder(makePatient(user), user)
        gone_patient = makePatient(user)
        gone = makeOrder(gone_patient, user)
        gone_patient.deleted_at = timezone.now()
        gone_patient.save()

        listed = ids(client)

        assert listed == {str(kept.pk)} and str(gone.pk) not in listed

    def test_excluded_with_every_filter_and_search(self, desk):
        user, client = desk
        patient = makePatient(user, last_name="ZZDELETEDNAME")
        order = makeOrder(patient, user, priority="stat", status="scheduled")
        patient.deleted_at = timezone.now()
        patient.save()

        for params in (
            {"status": "scheduled"},
            {"priority": "stat"},
            {"q": "ZZDELETEDNAME"},
            {"q": order.accession_number},
        ):
            assert ids(client, **params) == set(), params

    def test_restoring_the_patient_brings_the_orders_back(self, desk):
        user, client = desk
        patient = makePatient(user)
        order = makeOrder(patient, user)
        patient.deleted_at = timezone.now()
        patient.save()
        assert ids(client) == set()

        patient.deleted_at = None
        patient.save()

        assert ids(client) == {str(order.pk)}

    def test_count_matches_the_visible_rows(self, desk):
        user, client = desk
        makeOrder(makePatient(user), user)
        deleted = makePatient(user)
        for _ in range(2):
            makeOrder(deleted, user)
        deleted.deleted_at = timezone.now()
        deleted.save()

        body = client.get(reverse(URL)).json()

        assert body["count"] == 1 and len(body["results"]) == 1
