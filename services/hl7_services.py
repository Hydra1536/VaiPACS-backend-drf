"""HL7 outbox sender: sendHl7Message (docs/system-design-low-level.md §3.3, §7).

Logs carry the message id and an error code only: never the body, the ACK, the
URL's response or the API key. The DB `attempts` field is the truth, not Celery's
retry count.
"""

import logging
import random
from datetime import timedelta

import requests
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditStatus
from app_audit.utils import recordAudit
from app_exchange.enums import Hl7StatusEnum
from app_exchange.hl7 import ACK_ACKED, ACK_FAILED, ACK_RETRY, parseAck
from app_exchange.models import Hl7Message
from app_imaging.utils import lockStudy, setOrderStatus
from app_ris.enums import OrderStatusEnum

logger = logging.getLogger(__name__)

BACKOFF_SECONDS = (30, 120, 600, 1800, 7200)  # then the last one again
BACKOFF_JITTER = 0.1  # up to +10%
REQUEST_TIMEOUT = (5, 10)  # connect, read
ACK_MAX_BYTES = 64 * 1024
POST_OK = "ok"
RECEIVER_KEY_REJECTED = "receiver_key_rejected"  # a code, never the key itself


@shared_task(time_limit=60, ignore_result=True)
def sendHl7Message(message_id):
    """Celery entry point; one attempt per run, the next one is scheduled here."""
    sendHl7MessageNow(message_id)


def getBackoffSeconds(attempts) -> int:
    base = BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS)) - 1]
    return int(base * (1 + random.uniform(0, BACKOFF_JITTER)))


def claimMessage(message_id):
    """The pending message with attempts + 1, or None (unknown, or not pending)."""
    with transaction.atomic():
        message = (
            Hl7Message.objects.select_for_update()
            .select_related("dispatch")
            .filter(pk=message_id, status=Hl7StatusEnum.PENDING.value)
            .first()
        )
        if message is None:
            return None
        message.attempts += 1
        message.save(update_fields=["attempts", "updated_at"])
    return message


def postMessage(message) -> tuple[str, str | None, str]:
    """(ok / retry / failed, error code, ACK text) of one POST to HL7_RECEIVER_URL."""
    session = requests.Session()
    session.trust_env = False  # no proxy or .netrc from the environment
    try:
        response = session.post(
            settings.HL7_RECEIVER_URL,
            data=message.body.encode("utf-8"),
            headers={
                "Content-Type": "application/hl7-v2; charset=utf-8",
                "X-Receiver-Key": settings.HL7_RECEIVER_API_KEY,
            },
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
        try:
            status_code = response.status_code
            body = response.raw.read(ACK_MAX_BYTES, decode_content=True)
        finally:
            response.close()
    except requests.Timeout:
        return ACK_RETRY, "timeout", ""
    except requests.RequestException:
        return ACK_RETRY, "connection_error", ""
    finally:
        session.close()
    if status_code == 429:
        return ACK_RETRY, "http_429", ""
    if status_code >= 500:
        return ACK_RETRY, "http_5xx", ""
    if status_code == 401:  # our X-Receiver-Key is unset or differs from the receiver's
        return ACK_FAILED, RECEIVER_KEY_REJECTED, ""
    if not 200 <= status_code < 300:  # 3xx (no redirects) and other 4xx
        return ACK_FAILED, "http_4xx", ""
    return POST_OK, None, body.decode("utf-8", errors="replace")


def sendHl7MessageNow(message_id) -> str | None:
    """
    One delivery attempt: the task body. Returns the message's new status, or None
    when it was not pending (already acked, failed, or claimed by another run).
    """
    message = claimMessage(message_id)
    if message is None:
        return None
    outcome, error, ack_text = postMessage(message)
    if outcome == POST_OK:
        now = timezone.now()
        Hl7Message.objects.filter(
            pk=message.pk, status=Hl7StatusEnum.PENDING.value
        ).update(status=Hl7StatusEnum.SENT.value, sent_at=now, updated_at=now)
        outcome, error = parseAck(ack_text, message.control_id)
    return finishAttempt(message.pk, message.dispatch.study_id, outcome, error)


def finishAttempt(message_id, study_id, outcome, error) -> str | None:
    """Store the attempt's result; on AA the order moves reported -> dispatched."""
    with transaction.atomic():
        # the study first, like the dispatch views, so the two never deadlock
        study = lockStudy(study_id)
        message = (
            Hl7Message.objects.select_for_update()
            .filter(
                pk=message_id,
                status__in=[Hl7StatusEnum.PENDING.value, Hl7StatusEnum.SENT.value],
            )
            .first()
        )
        if message is None:
            return None
        now = timezone.now()
        message.next_attempt_at = None
        if outcome == ACK_ACKED:
            message.status = Hl7StatusEnum.ACKED.value
            message.acked_at = now
            message.last_error = None
            order_status = None
            if study.order.status == OrderStatusEnum.REPORTED.value:
                order_status = setOrderStatus(
                    study.order, OrderStatusEnum.DISPATCHED.value
                )
            recordAudit(
                None,
                audit_actions.HL7_ACKED,
                category=AuditCategory.WRITE,
                target=message,
                changes={"order_status": order_status} if order_status else None,
            )
        elif outcome == ACK_RETRY and message.attempts < settings.HL7_MAX_ATTEMPTS:
            delay = getBackoffSeconds(message.attempts)
            message.status = Hl7StatusEnum.PENDING.value
            message.last_error = error
            message.next_attempt_at = now + timedelta(seconds=delay)
            transaction.on_commit(
                lambda: sendHl7Message.apply_async((str(message_id),), countdown=delay)
            )
        else:
            message.status = Hl7StatusEnum.FAILED.value
            message.last_error = error
            recordAudit(
                None,
                audit_actions.HL7_FAILED,
                category=AuditCategory.WRITE,
                status=AuditStatus.FAILED,
                target=message,
                changes={"reason": error, "attempts": message.attempts},
            )
        message.save(
            update_fields=[
                "status",
                "acked_at",
                "last_error",
                "next_attempt_at",
                "updated_at",
            ]
        )
    logger.info(
        "HL7 message %s attempt %s: %s %s",
        message_id,
        message.attempts,
        message.status,
        error or "",
    )
    return message.status
