import ipaddress
import logging

from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.throttling import BaseThrottle

from app_audit.models import AuditCategory, AuditLog, AuditStatus

logger = logging.getLogger(__name__)

REDACTED = "[REDACTED]"
# a key is secret if it contains one of these (case-insensitive) ...
SECRET_KEY_PARTS = ("password", "token", "secret", "otp", "api_key", "authorization")
# ... or is exactly one of these (so "status_code" / "postcode" stay)
SECRET_KEYS = {"code"}
USER_AGENT_MAX_LENGTH = 512


def isSecretKey(key) -> bool:
    key = str(key).lower()
    return key in SECRET_KEYS or any(part in key for part in SECRET_KEY_PARTS)


def redactSecrets(value):
    """Copy of value with every secret-looking key's value replaced (nested)."""
    if isinstance(value, dict):
        return {
            key: REDACTED if isSecretKey(key) else redactSecrets(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redactSecrets(item) for item in value]
    return value


def getSnapshot(obj, fields) -> dict:
    """{field: value} of obj, JSON-safe, e.g. the "before" state of an update."""
    return {field: toJsonValue(getattr(obj, field)) for field in fields}


def toJsonValue(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if hasattr(value, "pk"):  # related object
        return value.pk
    return str(value)  # dates, decimals, files, enums


CHANGED_MARKER = "(changed)"


def getChanges(before: dict, after: dict, summarize=()) -> dict:
    """
    Only what changed, as {field: [old, new]}. Fields in `summarize` (large text
    like blog content) store CHANGED_MARKER instead of their values.
    """
    return {
        field: (
            CHANGED_MARKER
            if field in summarize
            else [before.get(field), after.get(field)]
        )
        for field in sorted(set(before) | set(after))
        if before.get(field) != after.get(field)
    }


def getClientIp(request):
    """Client IP, trusting NUM_PROXIES like the throttles do; None if invalid."""
    ident = BaseThrottle().get_ident(request)
    try:
        return str(ipaddress.ip_address(ident.strip()))
    except (ValueError, AttributeError):
        return None


def recordAudit(
    request,
    action: str,
    *,
    category: AuditCategory,
    status: AuditStatus = AuditStatus.SUCCESS,
    target=None,
    changes=None,
    actor=None,
    actor_email: str = "",
    target_repr: str | None = None,
):
    """
    Write one audit row (docs/agents/security.md). Call after the action.
    actor defaults to the logged-in user. `changes` is redacted before storing.
    target_repr overrides str(target), e.g. when str() would expose personal data.
    request=None: a background job (no actor, IP or user agent unless given).
    Never raises: a failed audit write is logged and the user's action goes on.
    """
    try:
        if actor is None:
            user = getattr(request, "user", None)
            actor = user if user is not None and user.is_authenticated else None
        if target is not None and target_repr is None:
            target_repr = str(target)
        if actor is not None and not actor_email:
            actor_email = actor.email or ""
        user_agent = (
            request.META.get("HTTP_USER_AGENT", "")[:USER_AGENT_MAX_LENGTH]
            if request is not None
            else ""
        )
        # own savepoint: a failed insert can't abort the caller's transaction
        with transaction.atomic():
            AuditLog.objects.create(
                category=category,
                action=action,
                status=status,
                actor=actor,
                actor_email=actor_email[:254],
                target_type=target._meta.label_lower if target is not None else "",
                target_id=str(target.pk) if target is not None else "",
                target_repr=(target_repr or "")[:255],
                changes=redactSecrets(changes) if changes is not None else None,
                ip=getClientIp(request) if request is not None else None,
                user_agent=user_agent,
            )
    except Exception:
        # action name only: never the payload (it may hold secrets)
        logger.exception("Failed to write audit log for %s", action)


# ------------------ purge (rows older than PURGE_MIN_DAYS only) ------------------

PURGE_MIN_DAYS = 365
PURGE_BATCH_SIZE = 5000


def getPurgeCutoff(older_than_days: int):
    return timezone.now() - timedelta(days=older_than_days)


def purgeAuditLogs(cutoff, batch_size: int = PURGE_BATCH_SIZE) -> int:
    """Delete rows created before cutoff, in batches; returns how many."""
    deleted = 0
    while True:
        ids = list(
            AuditLog.objects.filter(created_at__lt=cutoff)
            .order_by("id")
            .values_list("id", flat=True)[:batch_size]
        )
        if not ids:
            return deleted
        deleted += AuditLog.objects.filter(id__in=ids).delete()[0]
