"""HL7 v2.5.1 ORU^R01 builder and ACK parser (docs/system-design-low-level.md §4.4).

The builder's only input is the de-identified snapshot from deid.deidentifyStudy:
no PID-7 (birth date), age as OBR-13 "Age NN" / "Age 90+", years only for dates.
"""

import re
from datetime import timezone as dt_timezone

from django.conf import settings
from django.utils import timezone

from app_exchange.deid import NO_COMPARISON_NOTE, randomCode

ACK_ACKED = "acked"
ACK_RETRY = "retry"
ACK_FAILED = "failed"
SEGMENT_SPLIT_RE = re.compile(r"\r\n|\r|\n")
SHARED_PATH = "/exchange/v1/shared/"
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def newControlId() -> str:
    """MSH-10: VP- + 8 Crockford base32 characters from secrets."""
    return f"VP-{randomCode(8)}"


def escapeHl7(value) -> str:
    """ER7-escape a field value; every line break becomes \\.br\\ (a raw CR would end
    the segment). Run after the scrub."""
    text = "" if value is None else str(value)
    for raw, escaped in (
        ("\\", "\\E\\"),  # first, so the escapes below aren't escaped again
        ("|", "\\F\\"),
        ("^", "\\S\\"),
        ("&", "\\T\\"),
        ("~", "\\R\\"),
    ):
        text = text.replace(raw, escaped)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return CONTROL_CHARS_RE.sub("", text).replace("\n", "\\.br\\")


def buildSegment(name, fields: dict[int, str]) -> str:
    """name|field 1|field 2|... with the given fields set (1-based), the rest empty."""
    return "|".join([name] + [fields.get(n, "") for n in range(1, max(fields) + 1)])


def getManifestUrl(token) -> str:
    """The share link: a JSON manifest whose instance URLs stream de-identified DICOM."""
    return f"{settings.PUBLIC_API_BASE_URL}{SHARED_PATH}{token}"


def buildOru(snapshot, token, control_id, now=None) -> str:
    """
    The ER7 message (segments joined by \\r). snapshot: deidentifyStudy()'s dict;
    token: the dispatch's raw share token from issueShareToken.
    """
    escape = escapeHl7
    now = now or timezone.now()
    header = snapshot["header"]
    status = header["result_status"]
    # the word lists hold single words, so the name splits into given / family
    given, family = header["pseudonym_name"].split(" ", 1)
    segments = [
        "MSH|^~\\&|"
        + "|".join(
            [
                escape(settings.HL7_SENDING_APP),
                escape(settings.HL7_SENDING_FACILITY),
                "DEMO_RECEIVER",
                "DEMO_FACILITY",
                now.astimezone(dt_timezone.utc).strftime("%Y%m%d%H%M%S"),
                "",
                "ORU^R01^ORU_R01",
                escape(control_id),
                "P",
                "2.5.1",
            ]
        ),
        # PID-7 (birth date) stays empty: the DOB never leaves VaiPacs
        buildSegment(
            "PID",
            {
                1: "1",
                3: f"{escape(header['pseudonym_code'])}^^^VAIPACS^PI",
                5: f"{escape(family)}^{escape(given)}",
                8: escape(header["sex"]),
            },
        ),
        buildSegment(
            "OBR",
            {
                1: "1",
                3: escape(header["export_accession"]),
                4: f"{escape(header['procedure_code'])}^{escape(header['procedure'])}^L",
                7: str(header["exam_year"]),
                13: escape(header["age_band"]),
                22: str(header["report_year"]),
                25: status,
            },
        ),
    ]

    def addObx(value_type, observation, sub_id, value, extra=None):
        fields = {
            1: str(len(segments) - 2),
            2: value_type,
            3: observation,
            4: sub_id,
            5: value,
            11: status,
            **(extra or {}),
        }
        segments.append(buildSegment("OBX", fields))

    # one link for every image (current and comparison): the receiver reads the
    # manifest, then streams each de-identified DICOM from PACS storage
    counts = snapshot["counts"]
    addObx(
        "RP",
        "IMAGES^Shared images (DICOM)^L",
        "IMG",
        f"{escape(getManifestUrl(token))}^^APPLICATION^JSON",
    )

    comparison = snapshot["comparison"]
    if counts["comparison"]:
        # OBX-14: the prior's exam year only
        addObx(
            "TX",
            "COMPARISON_STUDY^Comparison study^L",
            "CMP",
            escape(f"{counts['comparison']} comparison images in the shared link"),
            {14: str(comparison["exam_year"])},
        )
    else:
        addObx(
            "TX",
            "COMPARISON_STUDY^Comparison study^L",
            "CMP",
            escape(NO_COMPARISON_NOTE),
        )

    clinical = snapshot["clinical_info"]
    for observation, text in (
        ("INDICATION^Clinical indication^L", clinical["indication"]["text"]),
        ("HISTORY^Relevant history^L", clinical["history"]["text"]),
        ("RISKFACTORS^Risk factors^L", ", ".join(clinical["risk_factors"])),
    ):
        if text.strip():  # blank ones are left out
            addObx("TX", observation, "CLIN", escape(text))

    report = snapshot["report"]
    for section in report["sections"]:
        if section["text"].strip():
            observation = (
                f"{escape(section['key'].upper())}^{escape(section['title'])}^L"
            )
            addObx("TX", observation, "RPT", escape(section["text"]))
    for addendum in report["addenda"]:
        addObx("TX", "ADDENDUM^Addendum^L", "RPT", escape(addendum["text"]))
    return "\r".join(segments)


def parseAck(text, control_id) -> tuple[str, str | None]:
    """
    (outcome, error code) of an ACK: acked / retry / failed. AA, CA -> acked;
    AE, CE -> retry (ack_error); AR, CR -> failed (ack_rejected); no MSA, another
    control ID or any other code -> retry (ack_invalid: an unknown ACK counts as AE).
    """
    segments = [segment for segment in SEGMENT_SPLIT_RE.split(text or "") if segment]
    separator = "|"
    if segments and segments[0].startswith("MSH") and len(segments[0]) > 3:
        separator = segments[0][3]
    for segment in segments:
        fields = segment.split(separator)
        if fields[0] != "MSA":
            continue
        code = fields[1].strip().upper() if len(fields) > 1 else ""
        acked_id = fields[2].strip() if len(fields) > 2 else ""
        if acked_id != control_id:
            return ACK_RETRY, "ack_invalid"
        if code in ("AA", "CA"):
            return ACK_ACKED, None
        if code in ("AE", "CE"):
            return ACK_RETRY, "ack_error"
        if code in ("AR", "CR"):
            return ACK_FAILED, "ack_rejected"
        return ACK_RETRY, "ack_invalid"
    return ACK_RETRY, "ack_invalid"
