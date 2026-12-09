"""SSRF guard and share-link fetch checks of the demo receiver (no network: requests
is faked). Synthetic data only."""

import json
import socket

import pytest
import requests

from app_receiver import utils
from app_receiver.utils import (
    FetchError,
    fetchShared,
    isAllowedShareUrl,
    maskTokens,
    toCleanManifest,
    toDicomBytes,
)

BASE = "http://127.0.0.1:8000/exchange/v1/shared/"
TOKEN = "Tok_" + "x" * 39
MANIFEST_URL = BASE + TOKEN
INSTANCE_URL = MANIFEST_URL + "/instances/3"
UID = "2.25.123456789"


@pytest.fixture(autouse=True)
def allowed_base(settings):
    settings.RECEIVER_ALLOWED_IMAGE_BASE = BASE
    settings.DEBUG = True  # no DNS lookups unless a test turns it off


def test_allowed_urls():
    assert isAllowedShareUrl(MANIFEST_URL, "manifest")
    assert isAllowedShareUrl(INSTANCE_URL, "instance")


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "http://evil.test:8000/exchange/v1/shared/" + TOKEN,  # other host
        "http://localhost:8000/exchange/v1/shared/" + TOKEN,  # same box, other name
        "http://127.0.0.1:8001/exchange/v1/shared/" + TOKEN,  # other port
        "http://127.0.0.1/exchange/v1/shared/" + TOKEN,  # default port 80
        "http://127.0.0.1:99999/exchange/v1/shared/" + TOKEN,  # bad port
        "https://127.0.0.1:8000/exchange/v1/shared/" + TOKEN,  # other scheme
        "ftp://127.0.0.1:8000/exchange/v1/shared/" + TOKEN,
        "file:///etc/passwd",
        "http://user@127.0.0.1:8000/exchange/v1/shared/" + TOKEN,  # userinfo
        "http://127.0.0.1:8000@evil.test/exchange/v1/shared/" + TOKEN,
        MANIFEST_URL + "?next=http://evil.test",  # query
        MANIFEST_URL + "?",
        MANIFEST_URL + "#frag",  # fragment
        BASE + "%2e%2e/admin/" + TOKEN,  # percent-encoding
        BASE + "../admin/" + TOKEN,  # path traversal
        BASE + TOKEN + "/../../../admin",
        "http://127.0.0.1:8000/exchange/v1/admin/../shared/" + TOKEN,
        "http://127.0.0.1:8000/exchange/v1/sharedX/" + TOKEN,  # other prefix
        BASE + "\\" + TOKEN,  # backslash
        BASE + " " + TOKEN,  # whitespace
        BASE + TOKEN + "\n",
        BASE + "x" * 19,  # token too short
        BASE + "x" * 129,  # token too long
        BASE + "x" * 40 + "!",  # character outside the token alphabet
        INSTANCE_URL,  # an image link where the manifest is expected
        BASE + "y" * 600,  # over 500 characters
    ],
)
def test_blocked_manifest_urls(url):
    assert not isAllowedShareUrl(url, "manifest")


@pytest.mark.parametrize(
    "suffix",
    ["/instances/0", "/instances/x", "/instances/1/x", "/instances/", "/instances/-1"],
)
def test_blocked_instance_urls(suffix):
    assert not isAllowedShareUrl(MANIFEST_URL + suffix, "instance")
    assert not isAllowedShareUrl(MANIFEST_URL, "instance")


def test_host_is_compared_case_insensitively(settings):
    settings.RECEIVER_ALLOWED_IMAGE_BASE = "http://Demo.Test:8000/exchange/v1/shared/"
    assert isAllowedShareUrl("http://DEMO.test:8000/exchange/v1/shared/" + TOKEN)


def test_no_base_configured_blocks_everything(settings):
    settings.RECEIVER_ALLOWED_IMAGE_BASE = ""
    settings.PUBLIC_API_BASE_URL = ""
    assert not isAllowedShareUrl(MANIFEST_URL)


def test_base_defaults_to_the_public_api_url(settings):
    settings.RECEIVER_ALLOWED_IMAGE_BASE = ""
    settings.PUBLIC_API_BASE_URL = "http://127.0.0.1:8000/"
    assert isAllowedShareUrl(MANIFEST_URL)


@pytest.mark.parametrize(
    "address,allowed",
    [
        ("127.0.0.1", True),
        ("169.254.169.254", False),  # cloud metadata
        ("169.254.10.1", False),  # link-local
        ("fd00:ec2::254", False),
        ("fe80::1", False),
    ],
)
def test_resolved_address_checked_when_debug_is_off(
    settings, monkeypatch, address, allowed
):
    settings.DEBUG = False
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(
        utils.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(family, socket.SOCK_STREAM, 6, "", (address, 0))],
    )
    assert isAllowedShareUrl(MANIFEST_URL) is allowed


def test_unresolvable_host_is_blocked_when_debug_is_off(settings, monkeypatch):
    settings.DEBUG = False

    def fail(*args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(utils.socket, "getaddrinfo", fail)
    assert not isAllowedShareUrl(MANIFEST_URL)


# ------------------ fetchShared with a fake requests session ------------------


GOOD_ANNOTATION = {
    "kind": "arrow",
    "geometry": {"from": [1, 2], "to": [3.5, 4]},
    "label": "Amber Falcon infarct",
    "measurement_mm": None,
    "color": "#FFD60A",
    "author": "someone",  # not whitelisted: dropped
}


def instanceRow(n, annotations=None, **extra):
    return {
        "n": n,
        "url": f"{MANIFEST_URL}/instances/{n}",  # dropped: never reaches the UI
        "sop_instance_uid": UID + str(n),
        "rows": 8,
        "columns": 8,
        "annotations": annotations,
        **extra,
    }


def seriesRow(instances, **extra):
    return {
        "part": "current",
        "study_instance_uid": UID,
        "series_instance_uid": UID + "0",
        "description": "AX DWI",
        "modality": "MR",
        "series_number": 3,
        "label": "AX DWI and ADC",
        "instances": instances,
        **extra,
    }


def manifestBody(series=None, **data):
    if series is None:
        series = [seriesRow([instanceRow(1, [GOOD_ANNOTATION]), instanceRow(2)])]
    return json.dumps(
        {
            "msg": "ok",
            "data": {
                "accession": "EXP-4H8D2K",
                "expires_at": "2026-12-04T10:00:00Z",
                "image_count": 2,
                "series": series,
                **data,
            },
        }
    ).encode()


def dicomBytes():
    return b"\0" * 128 + b"DICM" + b"synthetic"


class FakeResponse:
    def __init__(
        self, status_code=200, content_type="application/json", body=b"", headers=None
    ):
        self.status_code = status_code
        self.headers = {"Content-Type": content_type, **(headers or {})}
        self.body = body

    def iter_content(self, chunk_size):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def fake_session(monkeypatch):
    class FakeSession:
        calls: list[dict] = []
        response = FakeResponse(body=manifestBody())
        error: Exception | None = None

        def __init__(self):
            self.trust_env = True

        def get(self, url, **kwargs):
            FakeSession.calls.append(
                {"url": url, "trust_env": self.trust_env, **kwargs}
            )
            if FakeSession.error:
                raise FakeSession.error
            return FakeSession.response

        def close(self):
            pass

    monkeypatch.setattr(utils.requests, "Session", FakeSession)
    return FakeSession


def test_fetch_request_is_locked_down(fake_session):
    manifest = fetchShared(MANIFEST_URL, "manifest")
    assert manifest["image_count"] == 2
    (call,) = fake_session.calls
    assert call["allow_redirects"] is False
    assert call["stream"] is True
    assert call["timeout"] == (5, 10)
    assert call["trust_env"] is False


def test_fetch_instance_returns_the_dicom(fake_session):
    fake_session.response = FakeResponse(
        content_type="application/dicom", body=dicomBytes()
    )
    assert fetchShared(INSTANCE_URL, "instance") == dicomBytes()


def test_blocked_url_is_never_requested(fake_session):
    with pytest.raises(FetchError) as raised:
        fetchShared("http://evil.test/" + TOKEN, "manifest")
    assert raised.value.code == "url_not_allowed"
    assert not raised.value.transient
    assert fake_session.calls == []


@pytest.mark.parametrize(
    "status_code,code,transient",
    [
        (301, "redirect_blocked", False),
        (302, "redirect_blocked", False),
        (307, "redirect_blocked", False),
        (204, "http_2xx", False),
        (404, "link_expired", False),  # the sender's answer for an expired link
        (410, "link_expired", False),
        (401, "http_4xx", False),
        (429, "http_429", True),
        (500, "http_5xx", True),
        (503, "http_5xx", True),
    ],
)
def test_only_200_is_accepted(fake_session, status_code, code, transient):
    fake_session.response = FakeResponse(
        status_code=status_code, headers={"Location": "http://169.254.169.254/"}
    )
    with pytest.raises(FetchError) as raised:
        fetchShared(MANIFEST_URL, "manifest")
    assert (raised.value.code, raised.value.transient) == (code, transient)
    assert len(fake_session.calls) == 1  # the redirect is not followed


@pytest.mark.parametrize(
    "error,code",
    [
        (requests.Timeout(), "timeout"),
        (requests.ConnectionError(), "connection_error"),
    ],
)
def test_network_errors_are_transient(fake_session, error, code):
    fake_session.error = error
    with pytest.raises(FetchError) as raised:
        fetchShared(MANIFEST_URL, "manifest")
    assert (raised.value.code, raised.value.transient) == (code, True)


@pytest.mark.parametrize(
    "content_type,kind,url",
    [
        ("text/html", "manifest", MANIFEST_URL),
        ("application/dicom", "manifest", MANIFEST_URL),
        ("application/json", "instance", INSTANCE_URL),
        ("", "instance", INSTANCE_URL),
    ],
)
def test_wrong_content_type(fake_session, content_type, kind, url):
    fake_session.response = FakeResponse(content_type=content_type, body=b"{}")
    with pytest.raises(FetchError) as raised:
        fetchShared(url, kind)
    assert raised.value.code == "bad_content_type"


def test_declared_size_over_the_cap(fake_session):
    fake_session.response = FakeResponse(
        body=manifestBody(),
        headers={"Content-Length": str(utils.MANIFEST_MAX_BYTES + 1)},
    )
    with pytest.raises(FetchError) as raised:
        fetchShared(MANIFEST_URL, "manifest")
    assert raised.value.code == "too_large"


def test_streamed_size_over_the_cap(fake_session, settings):
    # no Content-Length: the body is counted while it streams
    settings.DICOM_MAX_FILE_MB = 1
    fake_session.response = FakeResponse(
        content_type="application/dicom", body=b" " * (2 * 1024 * 1024 + 1)
    )
    with pytest.raises(FetchError) as raised:
        fetchShared(INSTANCE_URL, "instance")
    assert raised.value.code == "too_large"


# ------------------ what comes back ------------------


@pytest.mark.parametrize("body", [b"", b"GIF89a....", b"\0" * 128 + b"DICX"])
def test_not_dicom_is_rejected(body):
    with pytest.raises(FetchError) as raised:
        toDicomBytes(body)
    assert raised.value.code == "invalid_dicom"


def test_manifest_whitelisted_and_urls_dropped():
    body = manifestBody(extra="dropped")
    manifest = toCleanManifest(body)
    assert manifest == {
        "accession": "EXP-4H8D2K",
        "expires_at": "2026-12-04T10:00:00Z",
        "image_count": 2,
        "series": [
            {
                "part": "current",
                "study_instance_uid": UID,
                "series_instance_uid": UID + "0",
                "description": "AX DWI",
                "modality": "MR",
                "series_number": 3,
                "label": "AX DWI and ADC",
                "instances": [
                    {
                        "n": 1,
                        "sop_instance_uid": UID + "1",
                        "rows": 8,
                        "columns": 8,
                        "annotations": [
                            {
                                "kind": "arrow",
                                "geometry": {"from": [1, 2], "to": [3.5, 4]},
                                "label": "Amber Falcon infarct",
                                "measurement_mm": None,
                                "color": "#FFD60A",
                            }
                        ],
                    },
                    {
                        "n": 2,
                        "sop_instance_uid": UID + "2",
                        "rows": 8,
                        "columns": 8,
                        "annotations": None,
                    },
                ],
            }
        ],
    }
    assert TOKEN not in json.dumps(manifest)


@pytest.mark.parametrize(
    "geometry_kind,geometry",
    [
        ("circle", {"center": [5, 5], "radius": 2}),
        ("rect", {"x": 1, "y": 1, "w": 3, "h": 4}),
        ("polygon", {"points": [[0, 0], [1, 0], [1, 1]]}),
        ("freehand", {"points": [[0, 0], [1, 1]]}),
        ("line", {"from": [0, 0], "to": [10, 0]}),
    ],
)
def test_every_annotation_kind_accepted(geometry_kind, geometry):
    row = {**GOOD_ANNOTATION, "kind": geometry_kind, "geometry": geometry}
    manifest = toCleanManifest(manifestBody([seriesRow([instanceRow(1, [row])])]))
    assert manifest["series"][0]["instances"][0]["annotations"][0]["geometry"] == (
        geometry
    )


def withAnnotation(**changes):
    return manifestBody([seriesRow([instanceRow(1, [{**GOOD_ANNOTATION, **changes}])])])


INVALID_MANIFESTS = [
    b"not json",
    b"[]",
    json.dumps({"msg": "ok", "data": None}).encode(),
    manifestBody("nope"),
    manifestBody(expires_at=None),
    manifestBody([seriesRow([instanceRow(1)], part="other")]),
    manifestBody([seriesRow([instanceRow(1)], study_instance_uid="1.2; DROP")]),
    manifestBody([seriesRow([instanceRow(1)], description="d" * 65)]),
    manifestBody([seriesRow([instanceRow(1)], series_number="3")]),
    manifestBody([seriesRow("nope")]),
    manifestBody([seriesRow([instanceRow(2)])]),  # numbering must start at 1
    manifestBody([seriesRow([instanceRow(1), instanceRow(1)])]),
    manifestBody([seriesRow([instanceRow(1, rows="8")])]),
    manifestBody([seriesRow([instanceRow(1, "nope")])]),
    manifestBody([seriesRow([instanceRow(1, [GOOD_ANNOTATION] * 501)])]),
    withAnnotation(kind="script"),
    withAnnotation(kind=["arrow"]),
    withAnnotation(geometry={"from": ["1", 2], "to": [3, 4]}),
    withAnnotation(geometry={"from": [True, 2], "to": [3, 4]}),
    withAnnotation(color="red;background:url(x)"),
    withAnnotation(label="x" * 501),
    withAnnotation(measurement_mm="12"),
    withAnnotation(kind="polygon", geometry={"points": [[0, 0]]}),
]


# short ids: a JSON body as the id overflows the Windows env var limit
# (pytest sets PYTEST_CURRENT_TEST)
@pytest.mark.parametrize(
    "body",
    INVALID_MANIFESTS,
    ids=[f"case{index}" for index in range(len(INVALID_MANIFESTS))],
)
def test_invalid_manifest(body):
    with pytest.raises(FetchError) as raised:
        toCleanManifest(body)
    assert raised.value.code == "invalid_json"


def test_mask_tokens():
    raw = (
        f"OBX|1|RP|IMAGES^Shared images (DICOM)^L|IMG|{MANIFEST_URL}^^APPLICATION^JSON"
    )
    masked = maskTokens(raw + "\r" + INSTANCE_URL)
    assert TOKEN not in masked
    assert masked.count("/shared/[token]") == 2
    assert "/shared/[token]/instances/3" in masked
