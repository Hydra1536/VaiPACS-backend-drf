from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from app_ris.enums import OrderStatusEnum, ProcedureEnum
from app_ris.models import AccessionCounter, Order, RisNumberCounter
from app_ris.signals import order_created
from utils_common.base_views import AdminBaseAPIView

RIS_COUNTER_NAME = "ris"


def takeNextCounterValue(counter_model, **lookup) -> int:
    """
    Bump the counter row matching `lookup` (created on first use) and return its new
    value. Call inside the transaction that saves the order: the row stays locked
    until it commits, so two orders never get the same number.
    """
    with transaction.atomic():
        counter = counter_model.objects.select_for_update().filter(**lookup).first()
        if counter is None:
            try:
                with transaction.atomic():  # savepoint: a lost race only undoes this
                    counter = counter_model.objects.create(**lookup)
            except IntegrityError:  # another request created the row first
                counter = counter_model.objects.select_for_update().get(**lookup)
        counter.last_value += 1
        counter.save(update_fields=["last_value", "updated_at"])
    return counter.last_value


def generateAccessionNumber(on_date=None) -> str:
    """Next "ACC-YYYYMMDD-NNNN" for the local date (LLD §4.1)."""
    on_date = on_date or timezone.localdate()
    value = takeNextCounterValue(AccessionCounter, date=on_date)
    return f"ACC-{on_date:%Y%m%d}-{value:04d}"


def generateRisNumber() -> str:
    """Next "RIS-000123": one global sequence, zero-padded to 6, wider past 999999."""
    return f"RIS-{takeNextCounterValue(RisNumberCounter, name=RIS_COUNTER_NAME):06d}"


def createOrder(
    *,
    patient,
    priority,
    clinical_indication,
    referring_physician,
    created_by,
    procedure=ProcedureEnum.MRI_BRAIN_STROKE.value,
    on_date=None,
    accession_number=None,
) -> Order:
    """A scheduled order with new accession and RIS numbers; sends order_created
    inside the same transaction, so a receiver failure (no study) rolls the order
    back too. on_date: accession date (default today), only for seeding backdated
    orders. accession_number: a fixed one instead (only the reserved test-bundle
    orders, ensureTestBundleOrders; updated 2026-12-06)."""
    with transaction.atomic():
        order = Order.objects.create(
            patient=patient,
            accession_number=accession_number or generateAccessionNumber(on_date),
            ris_number=generateRisNumber(),
            procedure=procedure,
            priority=priority,
            clinical_indication=clinical_indication,
            referring_physician=referring_physician,
            status=OrderStatusEnum.SCHEDULED.value,
            created_by=created_by,
        )
        order_created.send(sender=Order, order_id=order.pk, order=order)
    return order


class RisBaseAPIView(AdminBaseAPIView):
    """Admin view whose responses carry PHI: never cached by browsers or proxies."""

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response
