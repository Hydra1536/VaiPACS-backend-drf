"""Pure unit tests of the receiver's own ER7 parser and ACK builder (synthetic data)."""

import re

import pytest

from app_receiver.hl7 import (
    MAX_OBX_SEGMENTS,
    Hl7ParseError,
    buildAck,
    escapeHl7,
    parseOru,
    unescapeHl7,
)

BASE = "http://127.0.0.1:8000/exchange/v1/shared/"
TOKEN = "linkTOKEN_" + "a" * 34
MSH = (
    "MSH|^~\\&|VAIPACS|VAIPACS_DEMO|DEMO_RECEIVER|DEMO_FACILITY|20261130143000||"
    "ORU^R01^ORU_R01|VP-7F3K9Q2M|P|2.5.1"
)
PID = "PID|1||PSN-7K3Q-2M^^^VAIPACS^PI||Falcon^Amber|||F"
OBR = (
    "OBR|1||EXP-4H8D2K|MRBRAIN^MRI Brain stroke protocol^L|||2026||||||Age 51"
    "|||||||||2025|||F"
)
IMAGES = (
    f"OBX|1|RP|IMAGES^Shared images (DICOM)^L|IMG|{BASE}{TOKEN}^^APPLICATION^JSON"
    "||||||F"
)
COMPARISON = (
    "OBX|2|TX|COMPARISON_STUDY^Comparison study^L|CMP|3 comparison images in the "
    "shared link||||||F|||2024"
)
NO_COMPARISON = (
    "OBX|3|TX|COMPARISON_STUDY^Comparison study^L|CMP|No comparison study available"
    "||||||F"
)
CLIN_AND_RPT = [
    "OBX|4|TX|INDICATION^Clinical indication^L|CLIN|Weakness \\T\\ numbness"
    "\\.br\\onset 3 h||||||F",
    "OBX|5|TX|HISTORY^Relevant history^L|CLIN|a \\F\\ b \\S\\ c \\R\\ d \\E\\ e||||||F",
    "OBX|6|TX|RISKFACTORS^Risk factors^L|CLIN|Hypertension, Atrial fibrillation||||||F",
    "OBX|7|TX|FINDINGS^Findings^L|RPT|Restricted diffusion.\\.br\\No bleed.||||||F",
    "OBX|8|TX|IMPRESSION^Impression^L|RPT|Acute infarct.||||||F",
    "OBX|9|TX|ADDENDUM^Addendum^L|RPT|Late note.||||||F",
    "OBX|10|TX|OTHER^Other^L|ZZZ.1|ignored||||||F",
]


def buildMessage(*obx, msh=MSH, separator="\r"):
    return separator.join([msh, PID, OBR, *obx])


FULL_MESSAGE = buildMessage(IMAGES, COMPARISON, *CLIN_AND_RPT)


def test_parses_header():
    parsed = parseOru(FULL_MESSAGE)
    assert {key: parsed[key] for key in parsed if key not in SECTION_KEYS} == {
        "control_id": "VP-7F3K9Q2M",
        "message_type": "ORU^R01",
        "sending_app": "VAIPACS",
        "sending_facility": "VAIPACS_DEMO",
        "result_status": "F",
        "pseudonym_code": "PSN-7K3Q-2M",
        "pseudonym_name": "Amber Falcon",
        "sex": "F",
        "accession": "EXP-4H8D2K",
        "procedure": "MRI Brain stroke protocol",
        "age_band": "Age 51",
        "exam_year": 2026,
        "report_year": 2025,
    }


SECTION_KEYS = {
    "manifest_url",
    "clinical_info",
    "report_sections",
    "comparison_exam_year",
}


def test_one_image_link_and_the_comparison_year():
    parsed = parseOru(FULL_MESSAGE)
    assert parsed["manifest_url"] == BASE + TOKEN
    assert parsed["comparison_exam_year"] == 2024


def test_clinical_info_is_unescaped_and_keyed():
    parsed = parseOru(FULL_MESSAGE)
    assert parsed["clinical_info"] == {
        "indication": "Weakness & numbness\nonset 3 h",
        "history": "a | b ^ c ~ d \\ e",
        "risk_factors": ["Hypertension", "Atrial fibrillation"],
    }


def test_report_sections_in_order_with_addenda_and_unknown_prefix_ignored():
    parsed = parseOru(FULL_MESSAGE)
    assert parsed["report_sections"] == [
        {
            "key": "findings",
            "title": "Findings",
            "text": "Restricted diffusion.\nNo bleed.",
        },
        {"key": "impression", "title": "Impression", "text": "Acute infarct."},
        {"key": "addendum", "title": "Addendum", "text": "Late note."},
    ]
    assert "ignored" not in str(parsed)


def test_no_comparison_note_leaves_year_null():
    parsed = parseOru(buildMessage(IMAGES, NO_COMPARISON))
    assert parsed["comparison_exam_year"] is None
    assert parsed["manifest_url"] == BASE + TOKEN
    assert parsed["clinical_info"] == {
        "indication": "",
        "history": "",
        "risk_factors": [],
    }
    assert parsed["report_sections"] == []


@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n"])
def test_any_segment_separator(separator):
    parsed = parseOru(buildMessage(IMAGES, separator=separator) + separator)
    assert parsed["manifest_url"] == BASE + TOKEN


def test_no_image_link_is_null():
    assert parseOru(buildMessage(NO_COMPARISON))["manifest_url"] is None


def test_encoding_characters_come_from_msh_2():
    msh = MSH.replace("^~\\&", "$~\\&", 1).replace("ORU^R01^ORU_R01", "ORU$R01")
    pid = PID.replace("^", "$")
    obr = OBR.replace("^", "$")
    obx = "OBX|1|TX|FINDINGS$Findings$L|RPT|a ^ caret \\S\\ dollar||||||F"
    parsed = parseOru("\r".join([msh, pid, obr, obx]))
    assert parsed["pseudonym_name"] == "Amber Falcon"
    assert parsed["report_sections"][0] == {
        "key": "findings",
        "title": "Findings",
        "text": "a ^ caret $ dollar",
    }


def test_obx_cap():
    obx = "OBX|{}|TX|FINDINGS^Findings^L|RPT|x||||||F"
    at_cap = [obx.format(n) for n in range(1, MAX_OBX_SEGMENTS + 1)]
    assert len(parseOru(buildMessage(*at_cap))["report_sections"]) == 500
    with pytest.raises(Hl7ParseError) as raised:
        parseOru(buildMessage(*at_cap, obx.format(501)))
    assert raised.value.reason == "too_many_obx"
    assert raised.value.control_id == "VP-7F3K9Q2M"  # the ACK AR can echo it


@pytest.mark.parametrize(
    "text,reason",
    [
        ("", "bad_msh"),
        (None, "bad_msh"),
        ("PID|1||X", "bad_msh"),
        ("MSH", "bad_msh"),
        ("MSH|^~\\", "bad_msh"),
        (MSH.replace("^~\\&", "^^\\&", 1), "bad_msh"),  # repeated delimiter
        (MSH.replace("MSH|", "MSHA", 1), "bad_msh"),  # alphanumeric separator
        (MSH.replace("ORU^R01^ORU_R01", "ADT^A01"), "not_oru_r01"),
        (MSH.replace("VP-7F3K9Q2M", ""), "bad_control_id"),
        (MSH.replace("VP-7F3K9Q2M", "VP-" + "9" * 18), "bad_control_id"),  # 21
        (MSH.replace("VP-7F3K9Q2M", "VP 7F3K"), "bad_control_id"),
    ],
)
def test_bad_msh(text, reason):
    message = (
        text if not text or not text.startswith("MSH|^") else buildMessage(msh=text)
    )
    with pytest.raises(Hl7ParseError) as raised:
        parseOru(message)
    assert raised.value.reason == reason
    assert raised.value.control_id == ""


@pytest.mark.parametrize(
    "message,reason",
    [
        ("\r".join([MSH, PID]), "missing_obr"),
        (buildMessage().replace("|||F", "|||X"), "bad_result_status"),
        (buildMessage().replace("EXP-4H8D2K", "E" * 21), "accession_too_long"),
        (buildMessage(IMAGES, IMAGES), "duplicate_image_link"),
        (buildMessage(IMAGES.replace("OBX|1|", "OBX|x|")), "bad_set_id"),
    ],
)
def test_bad_body(message, reason):
    with pytest.raises(Hl7ParseError) as raised:
        parseOru(message)
    assert raised.value.reason == reason
    assert raised.value.control_id == "VP-7F3K9Q2M"
    assert raised.value.sending_app == "VAIPACS"


def test_unescape_single_pass_and_unknown_escapes_kept():
    assert unescapeHl7("\\E\\F\\E\\") == "\\F\\"
    assert unescapeHl7("a\\.br\\b") == "a\nb"
    assert unescapeHl7("\\H\\bold\\N\\") == "\\H\\bold\\N\\"


def test_escape_round_trip():
    text = "a|b^c&d~e\\f\r\ng\rh\ni"
    escaped = escapeHl7(text)
    assert not set("|^&~\r\n") & set(escaped)
    assert unescapeHl7(escaped) == "a|b^c&d~e\\f\ng\nh\ni"


def test_build_ack():
    ack = buildAck("VP-7F3K9Q2M", "AA", "VAI|PACS", "DEMO")
    msh, msa = ack.split("\r")
    fields = msh.split("|")
    assert fields[:6] == [
        "MSH",
        "^~\\&",
        "DEMO_RECEIVER",
        "DEMO_FACILITY",
        "VAI\\F\\PACS",
        "DEMO",
    ]
    assert re.fullmatch(r"\d{14}", fields[6])
    assert fields[8:] == ["ACK^R01^ACK", fields[9], "P", "2.5.1"]
    assert re.fullmatch(r"ACK-[0-9A-F]{8}", fields[9])
    assert msa == "MSA|AA|VP-7F3K9Q2M"
    assert buildAck("VP-1", "AA").split("\r")[0].split("|")[9] != fields[9]


def test_build_ack_reject_without_control_id():
    assert buildAck("", "AR").endswith("\rMSA|AR|")
