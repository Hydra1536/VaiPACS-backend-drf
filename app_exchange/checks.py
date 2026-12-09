"""System checks for the HL7 send path (run by manage.py commands, e.g. check, migrate)."""

from django.conf import settings
from django.core import checks

KEY_NAMES = ("HL7_RECEIVER_API_KEY", "RECEIVER_INBOX_API_KEY")


@checks.register()
def checkReceiverKeys(app_configs, **kwargs):
    """
    DEBUG only: the dev sender posts to the demo receiver on this server, so both keys
    must hold one shared value. Warnings name the keys, never their values.
    """
    if not settings.DEBUG:
        return []
    values = [(getattr(settings, name, "") or "").strip() for name in KEY_NAMES]
    hint = (
        "Set both keys in backend/.env to the same random value, then restart the "
        "server and the Celery worker."
    )
    if not all(values):
        missing = ", ".join(n for n, v in zip(KEY_NAMES, values) if not v)
        return [
            checks.Warning(
                f"{missing} empty: every result send fails with receiver_key_rejected.",
                hint=hint,
                id="app_exchange.W001",
            )
        ]
    if values[0] != values[1]:
        return [
            checks.Warning(
                "HL7_RECEIVER_API_KEY and RECEIVER_INBOX_API_KEY differ: the demo "
                "receiver rejects every send (receiver_key_rejected).",
                hint=hint,
                id="app_exchange.W002",
            )
        ]
    return []
