"""Receiver helpers: the SSRF-safe share-link fetch (brief §7), token masking and
the no-store admin base view. Logs carry ids and codes only, never a URL (it holds
a share token)."""

import ipaddress
import json
import math
import re
import socket
import time
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.utils.cache import add_never_cache_headers

from app_receiver.enums import ReceiverPartEnum
from utils_common.base_views import AdminBaseAPIView

SHARED_PATH = "/exchange/v1/shared/"
TOKEN_PATH_RE = {
    "manifest": re.compile(r"[A-Za-z0-9_-]{20,128}"),
    "instance": re.compile(r"[A-Za-z0-9_-]{20,128}/instances/[1-9][0-9]{0,5}"),
}
MASK_TOKEN_RE = re.compile(r"(/shared/)[A-Za-z0-9_-]+")
MASKED_TOKEN = r"\1[token]"
DEFAULT_PORTS = {"http": 80, "https": 443}
METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
}

FETCH_TIMEOUT = (5, 10)  # connect, read (per chunk)
# whole body, so a slow drip can't hold the request
FETCH_DEADLINE_SECONDS = {"manifest": 10, "instance": 30}
CHUNK_SIZE = 64 * 1024
MANIFEST_MAX_BYTES = 10 * 1024 * 1024
CONTENT_TYPES = {"manifest": "application/json", "instance": "application/dicom"}
DICOM_MAGIC_OFFSET = 128
DICOM_MAGIC = b"DICM"
EXPIRED_STATUSES = (404, 410)  # the sender answers 404 for an expired link

# manifest whitelist
UID_RE = re.compile(r"[0-9.]{1,64}")
MAX_SERIES = 2000
MAX_INSTANCES = 20000
TEXT_LIMITS = {"description": 64, "modality": 16, "label": 100, "accession": 20}

# annotation JSON whitelist (LLD §4.6)
POINT_GEOMETRY = {"arrow": ("from", "to"), "line": ("from", "to")}
POINTS_GEOMETRY = {"polygon": (3, 200), "freehand": (2, 2000)}
MAX_ANNOTATIONS = 500
MAX_LABEL_LENGTH = 500
COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")


class FetchError(Exception):
    """code: a short reason code (logged, never the URL); transient: retry helps."""

    def __init__(self, code, transient=False):
        super().__init__(code)
        self.code = code
        self.transient = transient


class ReceiverAdminBaseAPIView(AdminBaseAPIView):
    """Admin view, never cached (RisBaseAPIView's rule, without importing app_ris)."""

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response


def maskTokens(text):
    """The share token of every shared link replaced with [token]."""
    return MASK_TOKEN_RE.sub(MASKED_TOKEN, text)


def getAllowedLinkBase():
    base = getattr(settings, "RECEIVER_ALLOWED_IMAGE_BASE", "") or ""
    if base:
        return base
    public = getattr(settings, "PUBLIC_API_BASE_URL", "") or ""
    return public.rstrip("/") + SHARED_PATH if public else ""


def getEffectivePort(parts):
    try:
        return parts.port or DEFAULT_PORTS.get(parts.scheme)
    except ValueError:  # a port that isn't a number in 0-65535
        return None


def isBlockedHost(host):
    """True when the host resolves to a link-local or cloud-metadata address."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        mapped = getattr(address, "ipv4_mapped", None)
        for candidate in (address, mapped):
            if candidate is not None and (
                candidate.is_link_local or candidate in METADATA_IPS
            ):
                return True
    return False


def isAllowedShareUrl(url, kind="manifest"):
    """Only a share link (its manifest or one image) on RECEIVER_ALLOWED_IMAGE_BASE."""
    if not isinstance(url, str) or not url or len(url) > 500:
        return False
    if any(char in url for char in "%\\?#@") or any(char.isspace() for char in url):
        return False
    base = urlsplit(getAllowedLinkBase())
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in DEFAULT_PORTS or parts.scheme != base.scheme:
        return False
    if not parts.hostname or parts.hostname != base.hostname:
        return False
    port = getEffectivePort(parts)
    if port is None or port != getEffectivePort(base):
        return False
    base_path = base.path if base.path.endswith("/") else base.path + "/"
    if not parts.path.startswith(base_path):
        return False
    if not TOKEN_PATH_RE[kind].fullmatch(parts.path[len(base_path) :]):
        return False
    # shortcut: resolved before requests connects (DNS could change in between);
    # pin the IP in a transport adapter if the base host is ever a third party
    if not settings.DEBUG and isBlockedHost(parts.hostname):
        return False
    return True


def readCapped(response, limit, kind):
    length = response.headers.get("Content-Length", "")
    if length.isascii() and length.isdigit() and int(length) > limit:
        raise FetchError("too_large")
    deadline = time.monotonic() + FETCH_DEADLINE_SECONDS[kind]
    body = bytearray()
    for chunk in response.iter_content(CHUNK_SIZE):
        body.extend(chunk)
        if len(body) > limit:
            raise FetchError("too_large")
        if time.monotonic() > deadline:
            raise FetchError("timeout", transient=True)
    return bytes(body)


def getMaxBytes(kind):
    if kind == "manifest":
        return MANIFEST_MAX_BYTES
    # the sender's upload cap plus room for the rewritten header
    return (getattr(settings, "DICOM_MAX_FILE_MB", 50) + 1) * 1024 * 1024


def fetchShared(url, kind):
    """
    GET the share link's manifest ("manifest" -> a whitelisted dict, no URLs) or
    one of its images ("instance" -> DICOM Part 10 bytes). Raises FetchError;
    a 404 / 410 is link_expired (the sender answers 404 for an expired link).
    """
    if not isAllowedShareUrl(url, kind):
        raise FetchError("url_not_allowed")
    session = requests.Session()
    session.trust_env = False  # no proxy from the environment
    try:
        with session.get(
            url, stream=True, timeout=FETCH_TIMEOUT, allow_redirects=False
        ) as response:
            status_code = response.status_code
            if 300 <= status_code < 400:
                raise FetchError("redirect_blocked")
            if status_code in EXPIRED_STATUSES:
                raise FetchError("link_expired")
            if status_code == 429:
                raise FetchError("http_429", transient=True)
            if status_code >= 500:
                raise FetchError("http_5xx", transient=True)
            if status_code != 200:
                raise FetchError(f"http_{status_code // 100}xx")
            content_type = response.headers.get("Content-Type", "")
            if content_type.split(";")[0].strip().lower() != CONTENT_TYPES[kind]:
                raise FetchError("bad_content_type")
            body = readCapped(response, getMaxBytes(kind), kind)
    except requests.Timeout as error:
        raise FetchError("timeout", transient=True) from error
    except requests.RequestException as error:
        raise FetchError("connection_error", transient=True) from error
    finally:
        session.close()
    return toCleanManifest(body) if kind == "manifest" else toDicomBytes(body)


def toDicomBytes(body):
    """A DICOM Part 10 file (128-byte preamble + "DICM"), passed on as it came."""
    end = DICOM_MAGIC_OFFSET + len(DICOM_MAGIC)
    if body[DICOM_MAGIC_OFFSET:end] != DICOM_MAGIC:
        raise FetchError("invalid_dicom")
    return body


def isNumber(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def toPoint(value):
    if isinstance(value, list) and len(value) == 2 and all(map(isNumber, value)):
        return [value[0], value[1]]
    raise FetchError("invalid_json")


def toGeometry(kind, geometry):
    """A fresh geometry dict with numeric values only, per kind (LLD §4.6)."""
    if not isinstance(kind, str) or not isinstance(geometry, dict):
        raise FetchError("invalid_json")
    if kind in POINT_GEOMETRY:
        return {key: toPoint(geometry.get(key)) for key in POINT_GEOMETRY[kind]}
    if kind == "circle":
        radius = geometry.get("radius")
        if not isNumber(radius):
            raise FetchError("invalid_json")
        return {"center": toPoint(geometry.get("center")), "radius": radius}
    if kind == "rect":
        values = [geometry.get(key) for key in ("x", "y", "w", "h")]
        if not all(map(isNumber, values)):
            raise FetchError("invalid_json")
        return dict(zip(("x", "y", "w", "h"), values, strict=True))
    if kind in POINTS_GEOMETRY:
        points = geometry.get("points")
        low, high = POINTS_GEOMETRY[kind]
        if not isinstance(points, list) or not low <= len(points) <= high:
            raise FetchError("invalid_json")
        return {"points": [toPoint(point) for point in points]}
    raise FetchError("invalid_json")


def toLabel(label):
    """Text or None; a {text, highlights} label keeps its text only."""
    if isinstance(label, dict):
        label = label.get("text")
    if label is None or (isinstance(label, str) and len(label) <= MAX_LABEL_LENGTH):
        return label
    raise FetchError("invalid_json")


def toDimension(value):
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    raise FetchError("invalid_json")


def toCleanAnnotations(rows):
    """A manifest image's annotation list -> a whitelisted copy; None stays None."""
    if rows is None:
        return None
    if not isinstance(rows, list) or len(rows) > MAX_ANNOTATIONS:
        raise FetchError("invalid_json")
    annotations = []
    for row in rows:
        if not isinstance(row, dict):
            raise FetchError("invalid_json")
        kind = row.get("kind")
        measurement = row.get("measurement_mm")
        color = row.get("color")
        if measurement is not None and not isNumber(measurement):
            raise FetchError("invalid_json")
        if color is not None and not (
            isinstance(color, str) and COLOR_RE.fullmatch(color)
        ):
            raise FetchError("invalid_json")
        annotations.append(
            {
                "kind": kind,
                "geometry": toGeometry(kind, row.get("geometry")),
                "label": toLabel(row.get("label")),
                "measurement_mm": measurement,
                "color": color,
            }
        )
    return annotations


def toText(value, name, allow_null=False):
    """A string within its TEXT_LIMITS length (or None when allowed)."""
    if value is None and allow_null:
        return None
    if isinstance(value, str) and len(value) <= TEXT_LIMITS[name]:
        return value
    raise FetchError("invalid_json")


def toUid(value):
    if isinstance(value, str) and UID_RE.fullmatch(value):
        return value
    raise FetchError("invalid_json")


def toCleanManifest(body):
    """
    The share link's {msg, data:{accession, expires_at, image_count, series}} ->
    a whitelisted data dict. The image URLs are dropped: the receiver UI asks for
    image n through its own API, so the token never reaches the browser.
    """
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise FetchError("invalid_json") from error
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise FetchError("invalid_json")
    series_rows = data.get("series")
    if not isinstance(series_rows, list) or len(series_rows) > MAX_SERIES:
        raise FetchError("invalid_json")
    expires_at = data.get("expires_at")
    if not isinstance(expires_at, str) or len(expires_at) > 40:
        raise FetchError("invalid_json")
    series = []
    n = 0
    for row in series_rows:
        if not isinstance(row, dict) or row.get("part") not in (
            ReceiverPartEnum.getValues()
        ):
            raise FetchError("invalid_json")
        instances = []
        rows = row.get("instances")
        if not isinstance(rows, list):
            raise FetchError("invalid_json")
        for item in rows:
            n += 1
            # numbered 1..count in order: n is what the instance API is asked for
            if not isinstance(item, dict) or item.get("n") != n or n > MAX_INSTANCES:
                raise FetchError("invalid_json")
            instances.append(
                {
                    "n": n,
                    "sop_instance_uid": toUid(item.get("sop_instance_uid")),
                    "rows": toDimension(item.get("rows")),
                    "columns": toDimension(item.get("columns")),
                    "annotations": toCleanAnnotations(item.get("annotations")),
                }
            )
        series.append(
            {
                "part": row["part"],
                "study_instance_uid": toUid(row.get("study_instance_uid")),
                "series_instance_uid": toUid(row.get("series_instance_uid")),
                "description": toText(row.get("description"), "description"),
                "modality": toText(row.get("modality"), "modality"),
                "series_number": toDimension(row.get("series_number")),
                "label": toText(row.get("label"), "label", allow_null=True),
                "instances": instances,
            }
        )
    return {
        "accession": toText(data.get("accession"), "accession"),
        "expires_at": expires_at,
        "image_count": n,
        "series": series,
    }
