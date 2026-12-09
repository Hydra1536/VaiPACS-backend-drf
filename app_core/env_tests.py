import pytest
from django.core.exceptions import ImproperlyConfigured

from app_core.env import getBoolEnv, getEnv, getIntEnv, getListEnv, getRequiredEnv

NAME = "BOILERPLATE_TEST_VAR"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(NAME, raising=False)


def test_get_env_default_when_unset_or_empty(monkeypatch):
    assert getEnv(NAME, "fallback") == "fallback"
    monkeypatch.setenv(NAME, "")
    assert getEnv(NAME, "fallback") == "fallback"
    monkeypatch.setenv(NAME, "value")
    assert getEnv(NAME, "fallback") == "value"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_required_env_missing_names_the_variable(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv(NAME, value)
    with pytest.raises(ImproperlyConfigured, match=f"Missing required .* {NAME}"):
        getRequiredEnv(NAME)


def test_required_env_returns_value(monkeypatch):
    monkeypatch.setenv(NAME, "secret")
    assert getRequiredEnv(NAME) == "secret"


def test_int_env(monkeypatch):
    assert getIntEnv(NAME, 7) == 7
    monkeypatch.setenv(NAME, "42")
    assert getIntEnv(NAME, 7) == 42
    monkeypatch.setenv(NAME, "abc")
    with pytest.raises(ImproperlyConfigured, match=f"{NAME} must be a whole number"):
        getIntEnv(NAME, 7)


@pytest.mark.parametrize(
    "value, expected",
    [("true", True), ("True", True), ("1", True), ("false", False), ("0", False)],
)
def test_bool_env(monkeypatch, value, expected):
    monkeypatch.setenv(NAME, value)
    assert getBoolEnv(NAME, not expected) is expected


def test_bool_env_default_and_bad_value(monkeypatch):
    assert getBoolEnv(NAME, True) is True
    monkeypatch.setenv(NAME, "maybe")
    with pytest.raises(ImproperlyConfigured, match="true or false"):
        getBoolEnv(NAME, False)


def test_list_env(monkeypatch):
    assert getListEnv(NAME) == []
    monkeypatch.setenv(NAME, " a.com, b.com ,,")
    assert getListEnv(NAME) == ["a.com", "b.com"]
