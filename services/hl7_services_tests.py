from types import SimpleNamespace

import pytest

from app_exchange.hl7 import ACK_FAILED, ACK_RETRY
from services import hl7_services
from services.hl7_services import POST_OK, postMessage


class FakeSession:
    status_code = 200
    calls: list = []

    def __init__(self):
        self.trust_env = True

    def post(self, url, **kwargs):
        FakeSession.calls.append(kwargs["headers"])
        return SimpleNamespace(
            status_code=FakeSession.status_code,
            raw=SimpleNamespace(read=lambda *a, **k: b"MSA|AA|1"),
            close=lambda: None,
        )

    def close(self):
        pass


@pytest.fixture
def fake_session(monkeypatch, settings):
    settings.HL7_RECEIVER_API_KEY = "synthetic-key"
    FakeSession.calls = []
    monkeypatch.setattr(hl7_services.requests, "Session", FakeSession)
    return FakeSession


MESSAGE = SimpleNamespace(body="MSH|synthetic")


@pytest.mark.parametrize(
    "status_code,outcome,error",
    [
        (401, ACK_FAILED, "receiver_key_rejected"),
        (403, ACK_FAILED, "http_4xx"),
        (302, ACK_FAILED, "http_4xx"),
        (429, ACK_RETRY, "http_429"),
        (503, ACK_RETRY, "http_5xx"),
        (200, POST_OK, None),
    ],
)
def test_status_codes_map_to_plain_error_codes(
    fake_session, status_code, outcome, error
):
    fake_session.status_code = status_code
    result_outcome, result_error, _ = postMessage(MESSAGE)
    assert (result_outcome, result_error) == (outcome, error)


def test_rejected_key_error_never_carries_the_key(fake_session):
    fake_session.status_code = 401
    _, error, ack = postMessage(MESSAGE)
    assert "synthetic-key" not in f"{error}{ack}"
    assert len(error) <= 40  # Hl7Message.last_error is Char(40)
    assert fake_session.calls[0]["X-Receiver-Key"] == "synthetic-key"
