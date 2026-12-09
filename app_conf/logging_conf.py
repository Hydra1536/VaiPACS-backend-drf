import logging
import os
import re

# Imported by app_core/settings.py, so it must not import django.conf.settings.
# Console only: in Docker, logs belong on stdout. Use logging.getLogger(__name__).
LOG_LEVEL = os.getenv("LOG_LEVEL") or "INFO"

# a share link's token is a secret: request paths in logs show it masked
SHARE_TOKEN_PATH_RE = re.compile(r"(/shared/)[^/\s?#\"']+")
MASKED = "[MASKED]"


class MaskShareTokensFilter(logging.Filter):
    """Masks /shared/<token> in every record (e.g. django.request 5xx and 404
    warnings, the unhandled-error log, runserver's request lines)."""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:  # a broken format string: leave it to the handler
            return True
        if "/shared/" in message:
            record.msg = SHARE_TOKEN_PATH_RE.sub(r"\g<1>" + MASKED, message)
            record.args = ()
        return True


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        },
    },
    "filters": {
        "mask_share_tokens": {"()": MaskShareTokensFilter},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "filters": ["mask_share_tokens"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}
