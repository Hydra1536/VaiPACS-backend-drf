"""The demo receiver's own ER7 parser and ACK builder (ADR-5: nothing imported from
the core apps, so it also tests the sender's contract from the other side).

Parse errors carry a reason code only, never message text.
"""

import re
import secrets
from datetime import UTC, datetime

MAX_OBX_SEGMENTS = 500
CONTROL_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,20}")
SEGMENT_SPLIT_RE = re.compile(r"\r\n|\r|\n")
DEFAULT_FIELD_SEP = "|"
DEFAULT_ENCODING = "^~\\&"  # component, repetition, escape, subcomponent
RESULT_STATUSES = ("F", "C")
# OBX-3.1 of the CLIN group -> clinical_info key
CLIN_KEYS = {"INDICATION": "indication", "HISTORY": "history"}
CLIN_RISK_FACTORS = "RISKFACTORS"
# model column sizes: longer values are a contract violation, not truncated
MAX_LENGTHS = {
    "pseudonym_code": 20,
    "pseudonym_name": 81,
    "sex": 10,
    "accession": 20,
    "procedure": 100,
    "age_band": 10,
    "sub_id": 40,
    "url": 500,
}
ACK_APP = "DEMO_RECEIVER"
ACK_FACILITY = "DEMO_FACILITY"


class Hl7ParseError(Exception):
    """reason: a short code; control_id / sending_*: known once MSH is valid."""

    def __init__(self, reason, control_id="", sending_app="", sending_facility=""):
        super().__init__(reason)
        self.reason = reason
        self.control_id = control_id
        self.sending_app = sending_app
        self.sending_facility = sending_facility


def unescapeHl7(text, field_sep=DEFAULT_FIELD_SEP, encoding=DEFAULT_ENCODING):
    """The 5 delimiter escapes and \\.br\\ (-> newline), in one left-to-right pass;
    other escapes (\\H\\, \\X..\\) are left as they are."""
    component, repetition, escape, subcomponent = encoding[:4]
    replacements = {
        "F": field_sep,
        "S": component,
        "T": subcomponent,
        "R": repetition,
        "E": escape,
        ".br": "\n",
    }
    pattern = re.escape(escape) + r"(F|S|T|R|E|\.br)" + re.escape(escape)
    return re.sub(pattern, lambda match: replacements[match.group(1)], text)


def escapeHl7(text):
    """Our standard encoding only (used for values echoed in the ACK)."""
    for raw, escaped in (
        ("\\", "\\E\\"),  # first, so the escapes below aren't re-escaped
        ("|", "\\F\\"),
        ("^", "\\S\\"),
        ("&", "\\T\\"),
        ("~", "\\R\\"),
    ):
        text = text.replace(raw, escaped)
    return SEGMENT_SPLIT_RE.sub(lambda _match: "\\.br\\", text)


def toYear(value):
    """First 4 characters as a year (YYYY or a YYYYMMDD... timestamp), else None."""
    head = value[:4]
    if (
        len(head) == 4
        and head.isascii()
        and head.isdigit()
        and 1900 <= int(head) <= 2100
    ):
        return int(head)
    return None


class Er7Reader:
    """Separators from MSH; field/component access with unescaping."""

    def __init__(self, msh):
        if len(msh) < 8 or not msh.startswith("MSH"):
            raise Hl7ParseError("bad_msh")
        self.field_sep = msh[3]
        fields = msh.split(self.field_sep)
        encoding = fields[1] if len(fields) > 1 else ""
        delimiters = self.field_sep + encoding[:4]
        if (
            len(encoding) < 4
            or self.field_sep.isalnum()
            or len(set(delimiters)) != 5
            or any(char.isalnum() or char.isspace() for char in delimiters)
        ):
            raise Hl7ParseError("bad_msh")
        self.encoding = encoding[:4]
        self.component_sep, self.repetition_sep = self.encoding[0], self.encoding[1]
        # MSH-1 is the separator itself, so MSH-n is fields[n - 1]
        self.msh_fields = fields

    def mshField(self, number):
        index = number - 1
        return self.msh_fields[index] if index < len(self.msh_fields) else ""

    def unescape(self, text):
        return unescapeHl7(text, self.field_sep, self.encoding)

    def components(self, field):
        """Components of the field's first repetition, each unescaped."""
        first = field.split(self.repetition_sep)[0]
        return [self.unescape(part) for part in first.split(self.component_sep)]

    def component(self, field, index):
        parts = self.components(field)
        return parts[index] if index < len(parts) else ""

    def text(self, field):
        """A TX value: repetitions joined with newlines, unescaped."""
        return "\n".join(
            self.unescape(part) for part in field.split(self.repetition_sep)
        )


def segmentFields(segment, field_sep):
    """fields[n] is field n (fields[0] is the segment id); missing fields are ""."""
    fields = segment.split(field_sep)
    return fields + [""] * max(0, 26 - len(fields))


def toSetId(value):
    """OBX-1 (1..n): a small number, else a parse error."""
    if not (value.isascii() and value.isdigit()) or not 0 < int(value) <= 9999:
        raise Hl7ParseError("bad_set_id")
    return int(value)


def checkLength(name, value):
    if len(value) > MAX_LENGTHS[name]:
        raise Hl7ParseError(f"{name}_too_long")
    return value


def parseOru(text):
    """
    An ER7 ORU^R01 -> a plain dict (keys = ReceiverMessage fields, plus the
    sender's `sending_app` / `sending_facility` for the ACK). Raises
    Hl7ParseError. OBX are grouped by the OBX-4 prefix: IMG (one RP: the share
    link's manifest URL), CMP (the prior's exam year in OBX-14), CLIN, RPT; other
    prefixes are ignored.
    """
    if not isinstance(text, str):
        raise Hl7ParseError("bad_msh")
    segments = [segment for segment in SEGMENT_SPLIT_RE.split(text) if segment]
    if not segments:
        raise Hl7ParseError("bad_msh")
    reader = Er7Reader(segments[0])

    message_type = reader.components(reader.mshField(9))
    if message_type[:2] != ["ORU", "R01"]:
        raise Hl7ParseError("not_oru_r01")
    control_id = reader.mshField(10)
    if not CONTROL_ID_RE.fullmatch(control_id):
        raise Hl7ParseError("bad_control_id")
    sending_app = reader.component(reader.mshField(3), 0)[:40]
    sending_facility = reader.component(reader.mshField(4), 0)[:40]

    try:
        result = parseBody(reader, segments[1:])
    except Hl7ParseError as error:
        raise Hl7ParseError(
            error.reason, control_id, sending_app, sending_facility
        ) from error
    result.update(
        control_id=control_id,
        message_type="ORU^R01",
        sending_app=sending_app,
        sending_facility=sending_facility,
    )
    return result


def parseBody(reader, segments):
    sep = reader.field_sep
    pid = next((s for s in segments if s.startswith(f"PID{sep}")), None)
    obr = next((s for s in segments if s.startswith(f"OBR{sep}")), None)
    obx_segments = [s for s in segments if s.startswith(f"OBX{sep}")]
    if obr is None:
        raise Hl7ParseError("missing_obr")
    if len(obx_segments) > MAX_OBX_SEGMENTS:
        raise Hl7ParseError("too_many_obx")

    result = {}
    pid_fields = segmentFields(pid or "PID", sep)
    name = reader.components(pid_fields[5])
    result["pseudonym_code"] = checkLength(
        "pseudonym_code", reader.component(pid_fields[3], 0)
    )
    given, family = (name + [""])[1], name[0]
    result["pseudonym_name"] = checkLength(
        "pseudonym_name", " ".join(part for part in (given, family) if part)
    )
    result["sex"] = checkLength("sex", reader.component(pid_fields[8], 0))

    obr_fields = segmentFields(obr, sep)
    procedure = reader.components(obr_fields[4])
    result["accession"] = checkLength("accession", reader.component(obr_fields[3], 0))
    result["procedure"] = checkLength(
        "procedure", (procedure + [""])[1] or procedure[0]
    )
    result["exam_year"] = toYear(reader.component(obr_fields[7], 0))
    result["age_band"] = checkLength("age_band", reader.component(obr_fields[13], 0))
    result["report_year"] = toYear(reader.component(obr_fields[22], 0))
    result_status = reader.component(obr_fields[25], 0)
    if result_status not in RESULT_STATUSES:
        raise Hl7ParseError("bad_result_status")
    result["result_status"] = result_status

    manifest_url = None
    clinical_info = {"indication": "", "history": "", "risk_factors": []}
    report_sections = []
    comparison_exam_year = None
    for segment in obx_segments:
        fields = segmentFields(segment, sep)
        value_type = fields[2]
        identifier = reader.components(fields[3]) + [""]
        sub_id = checkLength("sub_id", fields[4])
        prefix = sub_id.split(".")[0]
        if prefix == "IMG" and value_type == "RP":
            if manifest_url is not None:
                raise Hl7ParseError("duplicate_image_link")
            toSetId(fields[1])
            manifest_url = checkLength("url", reader.component(fields[5], 0))
        elif prefix == "CMP":
            # TX: "<n> comparison images ..." with OBX-14 = the prior's exam year,
            # or "No comparison study available" (no year: stays null)
            comparison_exam_year = toYear(reader.component(fields[14], 0))
        elif prefix == "CLIN":
            key = identifier[0]
            if key in CLIN_KEYS:
                clinical_info[CLIN_KEYS[key]] = reader.text(fields[5])
            elif key == CLIN_RISK_FACTORS:
                labels = reader.text(fields[5]).split(",")
                clinical_info["risk_factors"] = [
                    label.strip() for label in labels if label.strip()
                ]
        elif prefix == "RPT":
            report_sections.append(
                {
                    "key": identifier[0].lower(),
                    "title": identifier[1] or identifier[0],
                    "text": reader.text(fields[5]),
                }
            )

    result.update(
        manifest_url=manifest_url,
        clinical_info=clinical_info,
        report_sections=report_sections,
        comparison_exam_year=comparison_exam_year,
    )
    return result


def buildAck(control_id, code, sending_app="", sending_facility=""):
    """ACK^R01: MSA-1 = code (AA / AR), MSA-2 = the message's MSH-10 (or "")."""
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    ack_id = f"ACK-{secrets.token_hex(4).upper()}"
    msh = "|".join(
        [
            "MSH",
            DEFAULT_ENCODING,
            ACK_APP,
            ACK_FACILITY,
            escapeHl7(sending_app),
            escapeHl7(sending_facility),
            timestamp,
            "",
            "ACK^R01^ACK",
            ack_id,
            "P",
            "2.5.1",
        ]
    )
    return f"{msh}\rMSA|{code}|{control_id}"
