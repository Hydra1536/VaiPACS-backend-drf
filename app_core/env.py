"""Typed readers for environment variables, used by settings.py.

They fail at startup with a message naming the variable, instead of a
confusing crash (or silent misbehaviour) later.
"""

import os

from django.core.exceptions import ImproperlyConfigured

TRUE_VALUES = ("true", "1", "yes")
FALSE_VALUES = ("false", "0", "no")


def getEnv(name, default=None):
    value = os.getenv(name)
    return default if value is None or value == "" else value


def getRequiredEnv(name):
    value = os.getenv(name)
    if value is None or value.strip() == "":
        raise ImproperlyConfigured(
            f"Missing required environment variable {name}. See .env.example."
        )
    return value


def getIntEnv(name, default):
    value = getEnv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ImproperlyConfigured(
            f"{name} must be a whole number, got {value!r}."
        ) from None


def getBoolEnv(name, default):
    value = getEnv(name)
    if value is None:
        return default
    if value.lower() in TRUE_VALUES:
        return True
    if value.lower() in FALSE_VALUES:
        return False
    raise ImproperlyConfigured(f"{name} must be true or false, got {value!r}.")


def getListEnv(name):
    """Comma-separated value as a list; unset or empty gives []."""
    value = getEnv(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]
