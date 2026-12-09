import pytest

from app_exchange.checks import checkReceiverKeys


@pytest.mark.parametrize(
    "debug,sender,inbox,ids",
    [
        (True, "", "", ["app_exchange.W001"]),
        (True, "synthetic-a", "", ["app_exchange.W001"]),
        (True, "", "synthetic-a", ["app_exchange.W001"]),
        (True, "synthetic-a", "synthetic-b", ["app_exchange.W002"]),
        (True, "synthetic-a", "synthetic-a", []),
        (False, "synthetic-a", "", []),  # prod: an external receiver, not the demo one
    ],
)
def test_receiver_key_check(settings, debug, sender, inbox, ids):
    settings.DEBUG = debug
    settings.HL7_RECEIVER_API_KEY = sender
    settings.RECEIVER_INBOX_API_KEY = inbox

    warnings = checkReceiverKeys(None)

    assert [w.id for w in warnings] == ids
    for warning in warnings:  # names the keys, never a value
        assert "synthetic" not in f"{warning.msg}{warning.hint}"
