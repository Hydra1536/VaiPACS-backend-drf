import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from app_exchange.enums import Hl7StatusEnum
from app_exchange.models import Hl7Message, ShareToken

# Celery autodiscovery imports <app>/tasks.py; the HL7 sender lives in services/
# (an outside HTTP call, backend/AGENTS.md §4).
from services.hl7_services import sendHl7Message

logger = logging.getLogger(__name__)

SHARE_TOKEN_KEEP_DAYS = 7  # expired links are kept this long, then deleted
STUCK_PENDING_MINUTES = 5  # a pending message this overdue lost its Celery task
REQUEUE_BATCH = 100


@shared_task(time_limit=60, ignore_result=True)
def purgeShareTokens():
    """Daily (CELERY_BEAT_SCHEDULE "purge-share-tokens"): delete long-expired links."""
    cutoff = timezone.now() - timedelta(days=SHARE_TOKEN_KEEP_DAYS)
    deleted, _ = ShareToken.objects.filter(expires_at__lt=cutoff).delete()
    logger.info("purgeShareTokens deleted %s share tokens", deleted)
    return deleted


@shared_task(time_limit=60, ignore_result=True)
def requeueStuckDispatches():
    """
    Every 5 minutes (CELERY_BEAT_SCHEDULE "requeue-stuck-dispatches"): a pending
    HL7 message whose attempt is STUCK_PENDING_MINUTES overdue (no worker when it
    was queued, a lost task) is queued again. next_attempt_at moves to now, so it
    isn't re-queued again before the next cutoff; claimMessage lets one run send.
    """
    now = timezone.now()
    cutoff = now - timedelta(minutes=STUCK_PENDING_MINUTES)
    ids = list(
        Hl7Message.objects.filter(status=Hl7StatusEnum.PENDING.value)
        .filter(
            Q(next_attempt_at__lte=cutoff)
            | Q(next_attempt_at__isnull=True, updated_at__lte=cutoff)
        )
        .order_by("next_attempt_at")
        .values_list("pk", flat=True)[:REQUEUE_BATCH]
    )
    if not ids:
        return 0
    Hl7Message.objects.filter(pk__in=ids, status=Hl7StatusEnum.PENDING.value).update(
        next_attempt_at=now, updated_at=now
    )
    for message_id in ids:
        sendHl7Message.delay(str(message_id))
    logger.info("requeueStuckDispatches re-queued %s HL7 messages", len(ids))
    return len(ids)
