import json
import os
import subprocess
import sys

import pytest

# Settings are read once at import, so each case loads them in a child process.
# Variables are set to "" rather than removed: load_dotenv never overrides a
# variable that is already set, so "" stops a local .env from filling it in.
READ_SETTINGS = (
    "import json; from app_core import settings as s; print(json.dumps({"
    "'ALLOWED_HOSTS': s.ALLOWED_HOSTS, "
    "'CORS_ALLOW_ALL_ORIGINS': s.CORS_ALLOW_ALL_ORIGINS, "
    "'CORS_ALLOWED_ORIGINS': s.CORS_ALLOWED_ORIGINS, "
    "'SESSION_COOKIE_SECURE': s.SESSION_COOKIE_SECURE, "
    "'CSRF_COOKIE_SECURE': s.CSRF_COOKIE_SECURE, "
    "'SECURE_SSL_REDIRECT': s.SECURE_SSL_REDIRECT, "
    "'SECURE_HSTS_SECONDS': s.SECURE_HSTS_SECONDS, "
    "'EMAIL_PORT': s.EMAIL_PORT, "
    "'DEFAULT_FROM_EMAIL': s.DEFAULT_FROM_EMAIL, "
    "'DATABASE_ENGINE': s.DATABASES['default']['ENGINE'], "
    "'DEID_UID_SALT': s.DEID_UID_SALT, "
    "'SECRET_KEY': s.SECRET_KEY, "
    "'REDIS_CACHE_URL': s.REDIS_CACHE_URL, "
    "'CACHE_LOCATION': s.CACHES['default']['LOCATION'], "
    "'CELERY_BROKER_URL': s.CELERY_BROKER_URL, "
    "'CELERY_RESULT_BACKEND': s.CELERY_RESULT_BACKEND, "
    "'EMAIL_USE_TLS': s.EMAIL_USE_TLS}))"
)
# a server database, so debug-off cases don't depend on the local .env's DB_ENGINE
POSTGRES_ENV = {
    "DB_ENGINE": "django.db.backends.postgresql",
    "DATABASE_NAME": "vaipacs_settings_test",
    "DB_HOST": "localhost",
}


def loadSettings(**overrides):
    env = {**os.environ, **overrides}
    return subprocess.run(
        [sys.executable, "-c", READ_SETTINGS],
        env=env,
        capture_output=True,
        text=True,
    )


def readSettings(**overrides):
    result = loadSettings(**overrides)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "name",
    [
        "DJANGO_APP_SECRET_KEY",
        "JWT_SECRET_KEY",
        "REDIS_URL",
        "EMAIL_HOST",
    ],
)
def test_missing_required_variable_stops_startup(name):
    result = loadSettings(**{name: ""})
    assert result.returncode != 0
    assert f"Missing required environment variable {name}" in result.stderr


def test_bad_int_stops_startup_with_clear_message():
    result = loadSettings(EMAIL_PORT="abc")
    assert result.returncode != 0
    assert "EMAIL_PORT must be a whole number" in result.stderr


def test_debug_off_requires_allowed_hosts():
    result = loadSettings(APP_DEBUG="False", ALLOWED_HOSTS="")
    assert result.returncode != 0
    assert "ALLOWED_HOSTS is required when APP_DEBUG is off" in result.stderr


# phase 6: debug off also needs the HL7 sender key and an https image allow-list
DEBUG_OFF_HL7_ENV = {
    "HL7_RECEIVER_API_KEY": "synthetic-test-key",
    "PUBLIC_API_BASE_URL": "https://api.example.com",
    "RECEIVER_ALLOWED_IMAGE_BASE": "",
}


# (updated 2026-12-05) debug off also needs a de-id salt and HSTS > 0
DEBUG_OFF_PROD_ENV = {
    "DEID_UID_SALT": "synthetic-test-salt",
    "SECURE_HSTS_SECONDS": "31536000",
}
DEBUG_OFF_ENV = {
    **POSTGRES_ENV,
    **DEBUG_OFF_HL7_ENV,
    **DEBUG_OFF_PROD_ENV,
    "APP_DEBUG": "False",
    "ALLOWED_HOSTS": "api.example.com",
    "SECURE_SSL_REDIRECT": "",
}


def test_debug_off_is_locked_down():
    conf = readSettings(
        **POSTGRES_ENV,
        **DEBUG_OFF_HL7_ENV,
        APP_DEBUG="False",
        ALLOWED_HOSTS="api.example.com",
        CORS_ALLOWED_ORIGINS="",
        SECURE_SSL_REDIRECT="",
        **DEBUG_OFF_PROD_ENV,
    )
    assert conf["ALLOWED_HOSTS"] == ["api.example.com"]
    assert conf["CORS_ALLOW_ALL_ORIGINS"] is False
    assert conf["CORS_ALLOWED_ORIGINS"] == []
    assert conf["SESSION_COOKIE_SECURE"] is True
    assert conf["CSRF_COOKIE_SECURE"] is True
    # opt-in per project
    assert conf["SECURE_SSL_REDIRECT"] is False
    assert conf["SECURE_HSTS_SECONDS"] == 31536000  # (updated 2026-12-05)


def test_debug_on_defaults():
    conf = readSettings(APP_DEBUG="True", ALLOWED_HOSTS="", CORS_ALLOWED_ORIGINS="")
    assert conf["ALLOWED_HOSTS"] == ["localhost", "127.0.0.1"]
    assert conf["CORS_ALLOW_ALL_ORIGINS"] is True
    assert conf["SESSION_COOKIE_SECURE"] is False


def test_cors_list_disables_allow_all_even_in_debug():
    conf = readSettings(
        APP_DEBUG="True", CORS_ALLOWED_ORIGINS="https://app.example.com"
    )
    assert conf["CORS_ALLOW_ALL_ORIGINS"] is False
    assert conf["CORS_ALLOWED_ORIGINS"] == ["https://app.example.com"]


def test_defaults_for_optional_numbers_and_sender():
    conf = readSettings(EMAIL_PORT="", DEFAULT_FROM_EMAIL="")
    assert conf["EMAIL_PORT"] == 587
    assert conf["DEFAULT_FROM_EMAIL"] == "webmaster@localhost"


def test_default_from_email_applies_to_any_provider():
    conf = readSettings(EMAIL_HOST="smtp.gmail.com", DEFAULT_FROM_EMAIL="hi@x.com")
    assert conf["DEFAULT_FROM_EMAIL"] == "hi@x.com"


def test_empty_db_engine_uses_sqlite_in_debug():
    conf = readSettings(APP_DEBUG="True", DB_ENGINE="")
    assert conf["DATABASE_ENGINE"] == "django.db.backends.sqlite3"


def test_empty_db_engine_stops_startup_when_debug_off():
    result = loadSettings(
        APP_DEBUG="False", ALLOWED_HOSTS="api.example.com", DB_ENGINE=""
    )
    assert result.returncode != 0
    assert "DB_ENGINE is required when APP_DEBUG is off" in result.stderr


def test_db_engine_set_uses_it():
    conf = readSettings(**POSTGRES_ENV)
    assert conf["DATABASE_ENGINE"] == "django.db.backends.postgresql"


@pytest.mark.parametrize("name", ["DATABASE_NAME", "DB_HOST"])
def test_db_engine_set_requires_name_and_host(name):
    result = loadSettings(**{**POSTGRES_ENV, name: ""})
    assert result.returncode != 0
    assert f"Missing required environment variable {name}" in result.stderr


def test_https_opt_ins():
    conf = readSettings(SECURE_SSL_REDIRECT="true", SECURE_HSTS_SECONDS="3600")
    assert conf["SECURE_SSL_REDIRECT"] is True
    assert conf["SECURE_HSTS_SECONDS"] == 3600


def test_debug_off_requires_hl7_receiver_api_key():
    result = loadSettings(
        **POSTGRES_ENV,
        **{**DEBUG_OFF_HL7_ENV, "HL7_RECEIVER_API_KEY": ""},
        APP_DEBUG="False",
        ALLOWED_HOSTS="api.example.com",
    )
    assert result.returncode != 0
    assert "HL7_RECEIVER_API_KEY is required when APP_DEBUG is off" in result.stderr


def test_debug_off_requires_https_receiver_image_base():
    result = loadSettings(
        **POSTGRES_ENV,
        **{
            **DEBUG_OFF_HL7_ENV,
            "RECEIVER_ALLOWED_IMAGE_BASE": "http://api.example.com/exchange/v1/shared-images/",
        },
        APP_DEBUG="False",
        ALLOWED_HOSTS="api.example.com",
    )
    assert result.returncode != 0
    assert "RECEIVER_ALLOWED_IMAGE_BASE must be an https URL" in result.stderr


# ------------------ production readiness (2026-12-05) ------------------


def test_debug_off_requires_deid_uid_salt():
    result = loadSettings(**{**DEBUG_OFF_ENV, "DEID_UID_SALT": ""})
    assert result.returncode != 0
    assert "DEID_UID_SALT is required when APP_DEBUG is off" in result.stderr


@pytest.mark.parametrize("hsts", ["", "0"])
def test_debug_off_requires_hsts(hsts):
    result = loadSettings(**{**DEBUG_OFF_ENV, "SECURE_HSTS_SECONDS": hsts})
    assert result.returncode != 0
    assert "SECURE_HSTS_SECONDS must be greater than 0" in result.stderr


def test_debug_off_loads_with_salt_and_hsts_and_ssl_redirect_optional():
    conf = readSettings(**DEBUG_OFF_ENV)
    assert conf["SECURE_SSL_REDIRECT"] is False
    assert conf["SECURE_HSTS_SECONDS"] == 31536000
    assert conf["DEID_UID_SALT"] == "synthetic-test-salt"


def test_debug_on_salt_falls_back_to_secret_key():
    conf = readSettings(APP_DEBUG="True", DEID_UID_SALT="")
    assert conf["DEID_UID_SALT"] == conf["SECRET_KEY"]


def test_debug_on_explicit_salt_wins():
    conf = readSettings(APP_DEBUG="True", DEID_UID_SALT="explicit-salt")
    assert conf["DEID_UID_SALT"] == "explicit-salt"


@pytest.mark.parametrize("value", ["true", "TRUE", "True", "1"])
def test_boolean_env_true_spellings(value):
    conf = readSettings(APP_DEBUG="True", SECURE_SSL_REDIRECT=value)
    assert conf["SECURE_SSL_REDIRECT"] is True


@pytest.mark.parametrize("value", ["false", "False", "FALSE", "0"])
def test_boolean_env_false_spellings(value):
    conf = readSettings(APP_DEBUG="True", EMAIL_USE_TLS=value)
    assert conf["EMAIL_USE_TLS"] is False


@pytest.mark.parametrize("name", ["APP_DEBUG", "EMAIL_USE_TLS", "MFA_ENABLE"])
def test_invalid_boolean_stops_startup(name):
    result = loadSettings(**{name: "maybe"})
    assert result.returncode != 0
    assert f"{name} must be true or false" in result.stderr


def test_cache_uses_next_redis_db_not_the_celery_one():
    conf = readSettings(
        REDIS_URL="redis://localhost:6379/1",
        REDIS_CACHE_URL="",
        IS_REDIS_SSL_ENABLED="",
    )
    assert conf["CELERY_BROKER_URL"].endswith("/1")
    assert conf["CACHE_LOCATION"] == "redis://localhost:6379/2"
    assert conf["CACHE_LOCATION"] != conf["CELERY_BROKER_URL"]


def test_cache_default_keeps_query_string():
    conf = readSettings(
        REDIS_URL="rediss://localhost:6379/1?foo=bar",
        REDIS_CACHE_URL="",
        IS_REDIS_SSL_ENABLED="",
    )
    assert conf["CACHE_LOCATION"] == "rediss://localhost:6379/2?foo=bar"


def test_redis_cache_url_override_wins():
    conf = readSettings(
        REDIS_URL="redis://localhost:6379/1",
        REDIS_CACHE_URL="redis://cache.example.com:6379/7",
    )
    assert conf["CACHE_LOCATION"] == "redis://cache.example.com:6379/7"


def test_redis_tls_adds_cert_required_with_single_question_mark():
    conf = readSettings(
        REDIS_URL="rediss://localhost:6379/1", IS_REDIS_SSL_ENABLED="true"
    )
    for key in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
        assert conf[key] == "rediss://localhost:6379/1?ssl_cert_reqs=CERT_REQUIRED"
        assert conf[key].count("?") == 1


def test_redis_tls_joins_existing_query_with_ampersand():
    conf = readSettings(
        REDIS_URL="rediss://localhost:6379/1?x=1", IS_REDIS_SSL_ENABLED="TRUE"
    )
    url = conf["CELERY_BROKER_URL"]
    assert url == "rediss://localhost:6379/1?x=1&ssl_cert_reqs=CERT_REQUIRED"
    assert url.count("?") == 1


def test_redis_tls_off_leaves_urls_untouched():
    conf = readSettings(
        REDIS_URL="redis://localhost:6379/1", IS_REDIS_SSL_ENABLED="false"
    )
    assert "ssl_cert_reqs" not in conf["CELERY_BROKER_URL"]
