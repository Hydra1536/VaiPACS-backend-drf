"""De-identification for the HL7 export (docs/system-design-low-level.md §4.2, §4.5).

PHI goes in, a de-identified dict (deidentifyStudy) or DICOM copy (deidentifyDicom)
comes out. Nothing here logs text or identifiers. The date of birth never leaves:
age goes out only via ageBand(), exam and report dates as the year only.
"""

import re
import secrets
from collections import defaultdict
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone
from pydicom.uid import UID

from app_exchange.enums import (
    HL7_PROCEDURES,
    RISK_FACTOR_LABELS,
    Hl7StatusEnum,
    ResultStatusEnum,
)
from app_exchange.models import Dispatch, PseudonymMap, StudyExportIdentity
from app_exchange.pseudonym_words import ADJECTIVES, ANIMALS
from app_exchange.utils import ageBand, exportUid, getSelectionData
from app_imaging.enums import BurnedInEnum
from app_imaging.models import Annotation, Instance
from app_imaging.utils import getExamDate
from app_report.enums import ReportStatusEnum
from app_ris.enums import PROCEDURE_LABELS

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # base32 without I, L, O, U
MAX_CREATE_TRIES = 10
NO_COMPARISON_NOTE = "No comparison study available"


class DispatchBlockedError(Exception):
    """Why the study can't be previewed or sent; code is an error code (LLD §5)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def randomCode(length) -> str:
    return "".join(secrets.choice(CROCKFORD) for _ in range(length))


def getOrCreateUnique(model, lookup, make_fields):
    """
    The row matching lookup, created with make_fields() (random values) on first
    use. A collision (a concurrent create, or a random value already taken) undoes
    only its savepoint and retries; after MAX_CREATE_TRIES: pseudonym_exhausted.
    """
    for _ in range(MAX_CREATE_TRIES):
        row = model.objects.filter(**lookup).first()
        if row is not None:
            return row
        try:
            with transaction.atomic():
                return model.objects.create(**lookup, **make_fields())
        except IntegrityError:
            continue
    raise DispatchBlockedError("pseudonym_exhausted")


def getOrCreatePseudonym(patient) -> PseudonymMap:
    """The patient's readable pseudonym; random, never derived from MRN, name or DOB."""
    return getOrCreateUnique(
        PseudonymMap,
        {"patient": patient},
        lambda: {
            "given_name": secrets.choice(ADJECTIVES),
            "family_name": secrets.choice(ANIMALS),
            "code": f"PSN-{randomCode(4)}-{randomCode(2)}",
        },
    )


def getOrCreateStudyExportIdentity(study) -> StudyExportIdentity:
    """The current study's export accession (EXP-XXXXXX); never for a comparison study."""
    return getOrCreateUnique(
        StudyExportIdentity,
        {"study": study},
        lambda: {"export_accession": f"EXP-{randomCode(6)}"},
    )


# ------------------ scrubText (LLD §4.5; rules in the phase 6 brief §4) ------------------

# Each replacement becomes \x00<private-use char>\x00 until the last pass, so a
# later rule can't match inside it (no letters, digits or separators in it).
SENTINEL_BASE = 0xF0000
SENTINEL_RE = re.compile("\x00([\U000f0000-\U000ffffd])\x00")

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}  # fmt: skip
MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
# no year: only "Mar" / "MAR", so the verb "may" survives
MONTH_ALT_CASED = "|".join(
    form
    for name in sorted(MONTHS, key=len, reverse=True)
    for form in (name.capitalize(), name.upper())
)
ORDINAL = r"(?:st|nd|rd|th)?"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
ACCESSION_RE = re.compile(r"\bACC-?\d{8}-?\d{4}\b", re.IGNORECASE)
RIS_NUMBER_RE = re.compile(r"\bRIS-?\d{6,}\b", re.IGNORECASE)
MRN_RE = re.compile(r"\bMRN[:#\s-]*[A-Z0-9-]{3,}\b", re.IGNORECASE)
UID_RE = re.compile(r"\b\d+(?:\.\d+){3,}\b")  # DICOM UIDs and IP addresses
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
FULL_DATE_RE = re.compile(
    r"\b(?P<iy>\d{4})[-/.](?P<im>\d{1,2})[-/.](?P<id>\d{1,2})\b"
    r"|\b(?P<na>\d{1,2})[-/.](?P<nb>\d{1,2})[-/.](?P<ny>\d{4})\b"
    rf"|\b(?P<dd>\d{{1,2}}){ORDINAL}\s+(?P<dm>{MONTH_ALT})\.?,?\s+(?P<dy>\d{{4}})\b"
    rf"|\b(?P<mm>{MONTH_ALT})\.?\s+(?P<md>\d{{1,2}}){ORDINAL},?\s+(?P<my>\d{{4}})\b"
    rf"|\b(?P<om>{MONTH_ALT})\.?,?\s+(?P<oy>\d{{4}})\b",
    re.IGNORECASE,
)
DAY_MONTH_RE = re.compile(
    rf"\b\d{{1,2}}{ORDINAL}\s+(?:{MONTH_ALT_CASED})\b\.?"
    rf"|\b(?:{MONTH_ALT_CASED})\.?\s+\d{{1,2}}{ORDINAL}\b"
)
PHONE_RE = re.compile(r"(?<![\w+])\+?\(?\d[\d().\s-]{8,}\d(?!\w)")
PHONE_MIN_DIGITS = 10
AGE_90_RE = re.compile(r"\b(?:9\d|1\d\d)(?=[- ]?(?:year|yr|y/o|yo\b))", re.IGNORECASE)
TITLE_ALT = r"(?:Mr|Mrs|Ms|Miss|Mx|Dr|patient)"
SHORT_NAME_LENGTH = 3  # shorter names are replaced only right after a title word


def isValidDate(year, month, day) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def utf16Length(text) -> int:
    """Highlight ranges are in UTF-16 code units, as the browser indexes strings."""
    return len(text.encode("utf-16-le")) // 2


def getNamePhrases(name) -> list[str]:
    """The whole name, plus each part of a multi-part name; longest first."""
    name = " ".join((name or "").split())
    parts = [part for part in re.split(r"[\s-]+", name) if part]
    return sorted({name, *parts} - {""}, key=len, reverse=True)


def makeScrubber(patient, orders, pseudonym):
    """
    scrub(text) -> (text, highlights) for one patient. orders: the current order
    and the comparison study's order (their accession and RIS numbers are replaced).
    highlights: [start, end] of every replaced spot in the output.
    """
    birth_date = patient.birth_date
    ids = {patient.mrn}
    for order in orders:
        ids.update({order.accession_number, order.ris_number})
    known_ids = sorted((value for value in ids if value), key=len, reverse=True)
    known_ids_re = re.compile(
        r"(?<![A-Za-z0-9])(?:"
        + "|".join(map(re.escape, known_ids))
        + r")(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    name_rules = []
    for real, fake in (
        (patient.first_name, pseudonym.given_name),
        (patient.last_name, pseudonym.family_name),
    ):
        for phrase in getNamePhrases(real):
            words = r"\s+".join(map(re.escape, phrase.split()))
            if len(phrase) >= SHORT_NAME_LENGTH:
                pattern = rf"(?<!\w)(){words}(?!\w)"
            else:
                pattern = rf"(\b{TITLE_ALT}\.?\s+){words}(?!\w)"
            name_rules.append((re.compile(pattern, re.IGNORECASE), fake))

    def scrub(text) -> tuple[str, list[list[int]]]:
        replacements: list[str] = []

        def mark(value) -> str:
            replacements.append(value)
            return f"\x00{chr(SENTINEL_BASE + len(replacements) - 1)}\x00"

        def replaceDate(match) -> str:
            groups = match.groupdict()
            if groups["om"]:  # "Mar 2024": the month and year of birth are the DOB too
                year, month = int(groups["oy"]), MONTHS[groups["om"].lower()]
                if (year, month) == (birth_date.year, birth_date.month):
                    return mark("[DATE]")
                return mark(str(year))
            if groups["iy"]:
                candidates = [(int(groups["iy"]), int(groups["im"]), int(groups["id"]))]
            elif groups["ny"]:  # DD/MM/YYYY or MM/DD/YYYY
                first, second = int(groups["na"]), int(groups["nb"])
                candidates = [
                    (int(groups["ny"]), second, first),
                    (int(groups["ny"]), first, second),
                ]
            elif groups["dy"]:
                candidates = [
                    (int(groups["dy"]), MONTHS[groups["dm"].lower()], int(groups["dd"]))
                ]
            else:
                candidates = [
                    (int(groups["my"]), MONTHS[groups["mm"].lower()], int(groups["md"]))
                ]
            valid = [value for value in candidates if isValidDate(*value)]
            if not valid:
                return match.group(0)
            if any(date(*value) == birth_date for value in valid):
                return mark("[DATE]")
            return mark(str(valid[0][0]))

        def replacePhone(match) -> str:
            digits = sum(char.isdigit() for char in match.group(0))
            return mark("[REDACTED]") if digits >= PHONE_MIN_DIGITS else match.group(0)

        text = (text or "").replace("\x00", "")
        # 1 contact and links
        text = EMAIL_RE.sub(lambda m: mark("[REDACTED]"), text)
        text = URL_RE.sub(lambda m: mark("[REDACTED]"), text)
        # 2 known IDs, 3 ID patterns
        if known_ids:
            text = known_ids_re.sub(lambda m: mark("[ID]"), text)
        for pattern in (ACCESSION_RE, RIS_NUMBER_RE, MRN_RE, UID_RE):
            text = pattern.sub(lambda m: mark("[ID]"), text)
        text = SSN_RE.sub(lambda m: mark("[REDACTED]"), text)
        # 4 date of birth, 5 other dates
        text = FULL_DATE_RE.sub(replaceDate, text)
        text = DAY_MONTH_RE.sub(lambda m: mark("[DATE]"), text)
        # 6 phone numbers, 7 ages over 89
        text = PHONE_RE.sub(replacePhone, text)
        text = AGE_90_RE.sub(lambda m: mark("90+"), text)
        # 8 names (a short name only after a title word, which is kept)
        for pattern, fake in name_rules:
            text = pattern.sub(
                lambda m, fake=fake: m.group(1) + mark(fake),
                text,
            )

        output: list[str] = []
        highlights: list[list[int]] = []
        position = 0
        for index, piece in enumerate(SENTINEL_RE.split(text)):
            if index % 2:  # a captured sentinel
                piece = replacements[ord(piece) - SENTINEL_BASE]
                highlights.append([position, position + utf16Length(piece)])
            output.append(piece)
            position += utf16Length(piece)
        return "".join(output), highlights

    return scrub


def scrubText(text, patient, orders) -> tuple[str, list[list[int]]]:
    """Scrubbed text and highlight ranges; deidentifyStudy reuses one makeScrubber."""
    return makeScrubber(patient, orders, getOrCreatePseudonym(patient))(text)


# ------------------ deidentifyStudy ------------------


def isSigned(report) -> bool:
    return report is not None and report.status != ReportStatusEnum.DRAFT.value


def getResultStatus(study, report_version) -> str:
    """C when an earlier, non-failed dispatch sent an older report version."""
    corrected = (
        Dispatch.objects.filter(study=study, report_version__lt=report_version)
        .exclude(message__status=Hl7StatusEnum.FAILED.value)
        .exists()
    )
    return (ResultStatusEnum.CORRECTED if corrected else ResultStatusEnum.FINAL).value


def toHighlighted(scrub, text) -> dict:
    text, highlights = scrub(text)
    return {"text": text, "highlights": highlights}


def getPreviewSeries(groups, scrub) -> list[dict]:
    """Selection groups -> preview series rows; images get annotations later."""
    return [
        {
            "series_id": group["series_id"],
            "description": scrub(group["description"])[0],
            "modality": group["modality"],
            "series_number": group["series_number"],
            "slot": group["slot"],
            "slot_label": group["slot_label"],
            "ready_count": group["ready_count"],
            "selected_count": len(group["instance_ids"]),
            "images": [
                {"instance_id": instance_id, "annotations": []}
                for instance_id in group["instance_ids"]
            ],
        }
        for group in groups
    ]


def getBlockers(selection) -> list[dict]:
    """
    Why the current selection can't be sent, in check order (POST answers with the
    first): nothing_selected (a send needs >= 1 current image; any series may go),
    burned_in_image (instance_ids: an image flagged after it was picked).
    """
    blockers: list[dict] = []
    if selection["counts"]["current"] == 0:
        blockers.append({"code": "nothing_selected"})
    picked = [
        instance_id
        for part in ("items", "comparison_items")
        for group in selection[part]
        for instance_id in group["instance_ids"]
    ]
    burned = list(
        Instance.objects.filter(
            pk__in=picked, burned_in=BurnedInEnum.YES.value
        ).values_list("id", flat=True)
    )
    if burned:
        blockers.append({"code": "burned_in_image", "instance_ids": burned})
    return [{"instance_ids": [], **blocker} for blocker in blockers]


def deidentifyStudy(study, report) -> dict:
    """
    The dispatch preview dict, also the snapshot the send freezes (buildManifest,
    buildOru). study comes from getStudyQueryset() or lockStudy(); report from
    getReportQueryset() (or None). `blockers` lists why it can't be sent yet.
    Raises DispatchBlockedError: report_not_signed, pseudonym_exhausted.
    """
    if not isSigned(report):
        raise DispatchBlockedError("report_not_signed")
    selection = getSelectionData(study)

    order = study.order
    patient = order.patient
    prior_order = study.comparison_study.order if study.comparison_study_id else None
    pseudonym = getOrCreatePseudonym(patient)
    identity = getOrCreateStudyExportIdentity(study)
    scrub = makeScrubber(
        patient, [order, prior_order] if prior_order else [order], pseudonym
    )
    current_series = getPreviewSeries(selection["items"], scrub)
    comparison_series = getPreviewSeries(selection["comparison_items"], scrub)
    current = [image for series in current_series for image in series["images"]]
    has_comparison = selection["counts"]["comparison"] > 0

    include_annotations = selection["include_annotations"]
    annotations: dict = defaultdict(list)
    if include_annotations:
        rows = Annotation.objects.filter(
            instance_id__in=[row["instance_id"] for row in current],
            deleted_at__isnull=True,
        ).order_by("created_at", "id")
        for item in rows:
            annotations[item.instance_id].append(
                {
                    "kind": item.kind,
                    "geometry": item.geometry,
                    "color": item.color,
                    "measurement_mm": (
                        float(item.measurement_mm)
                        if item.measurement_mm is not None
                        else None
                    ),
                    "label": toHighlighted(scrub, item.label) if item.label else None,
                }
            )
    for row in current:
        row["annotations"] = annotations[row["instance_id"]]

    code, label = HL7_PROCEDURES.get(
        order.procedure, (order.procedure.upper(), PROCEDURE_LABELS[order.procedure])
    )
    clinical_info = selection["clinical_info"]
    age_band = selection["patient"]["age_band"]  # ageBand(): never the DOB
    return {
        "header": {
            "pseudonym_name": f"{pseudonym.given_name} {pseudonym.family_name}",
            "pseudonym_code": pseudonym.code,
            "sex": patient.sex,
            "age_band": age_band,
            "exam_year": getExamDate(order).year,
            "report_year": timezone.localtime(report.signed_at).year,
            "export_accession": identity.export_accession,
            "procedure_code": code,
            "procedure": label,
            "result_status": getResultStatus(study, report.version),
        },
        "counts": selection["counts"],
        "blockers": getBlockers(selection),
        "current": {
            "include_annotations": include_annotations,
            "age_band": age_band,
            "series": current_series,
        },
        "comparison": {
            "exam_year": getExamDate(prior_order).year if has_comparison else None,
            "age_band": (
                ageBand(patient.birth_date, getExamDate(prior_order))
                if has_comparison
                else None
            ),
            "series": comparison_series,
            "note": None if has_comparison else NO_COMPARISON_NOTE,
        },
        "clinical_info": {
            "indication": toHighlighted(scrub, clinical_info["indication"]),
            "history": toHighlighted(scrub, clinical_info["history"]),
            "risk_factors": [
                RISK_FACTOR_LABELS[value] for value in clinical_info["risk_factors"]
            ],
            "age_band": age_band,
            "sex": patient.sex,
        },
        "report": {
            "sections": [
                {
                    "key": section["key"],
                    "title": section["title"],
                    **toHighlighted(scrub, section["text"]),
                }
                for section in report.sections
            ],
            "addenda": [
                toHighlighted(scrub, addendum.text) for addendum in report.addenda.all()
            ],
        },
    }


# ------------------ deidentifyDicom (the share link's DICOM stream) ------------------
# The stored file never changes: each fetch reads it and de-identifies a copy
# (DICOM PS3.15 basic profile, trimmed to what VaiPacs stores). No value is logged.

# removed wherever they appear (sequences too); the top-level patient, accession,
# description and UID values are written afterwards from the manifest
DICOM_REMOVE_KEYWORDS = frozenset(
    {
        # patient identifiers and demographics (the date of birth never leaves)
        "PatientID", "IssuerOfPatientID", "IssuerOfPatientIDQualifiersSequence",
        "OtherPatientIDs", "OtherPatientIDsSequence", "OtherPatientNames",
        "PatientBirthDate", "PatientBirthTime", "PatientBirthName",
        "PatientMotherBirthName", "PatientAddress", "PatientTelephoneNumbers",
        "PatientTelecomInformation", "CountryOfResidence", "RegionOfResidence",
        "MilitaryRank", "BranchOfService", "MedicalRecordLocator", "EthnicGroup",
        "Occupation", "PatientReligiousPreference", "PatientInsurancePlanCodeSequence",
        "PatientComments", "AdditionalPatientHistory", "MedicalAlerts", "Allergies",
        "ReferencedPatientSequence", "PatientState",
        # institution, people and devices
        "InstitutionName", "InstitutionAddress", "InstitutionalDepartmentName",
        "InstitutionCodeSequence", "InstitutionalDepartmentTypeCodeSequence",
        "ReferringPhysicianAddress", "ReferringPhysicianTelephoneNumbers",
        "ReferringPhysicianIdentificationSequence",
        "PhysiciansOfRecordIdentificationSequence",
        "PerformingPhysicianIdentificationSequence",
        "PhysiciansReadingStudyIdentificationSequence",
        "OperatorIdentificationSequence", "RequestingService", "StationName",
        "DeviceSerialNumber",
        # request and visit identifiers, free-text descriptions
        "AccessionNumber", "StudyID", "RequestedProcedureID",
        "ScheduledProcedureStepID", "PerformedProcedureStepID", "AdmissionID",
        "IssuerOfAdmissionIDSequence", "ServiceEpisodeID", "RequestAttributesSequence",
        "StudyDescription", "SeriesDescription", "ProtocolName",
        "PerformedProcedureStepDescription", "RequestedProcedureDescription",
        "AdmittingDiagnosesDescription", "AdmittingDiagnosesCodeSequence",
    }
)  # fmt: skip
# person names, free text, times, date-times and ages anywhere; UN can hold anything
DICOM_REMOVE_VRS = frozenset({"PN", "LT", "ST", "UT", "TM", "DT", "AS", "UN"})
DICOM_YEAR_DATES = frozenset(
    {"StudyDate", "SeriesDate", "AcquisitionDate", "ContentDate"}
)
DICOM_DOB_KEYWORDS = frozenset({"PatientBirthDate", "PatientBirthTime"})
DICOM_KEEP_UIDS = frozenset({"TransferSyntaxUID", "ImplementationClassUID"})
FILE_META_KEEP = frozenset(
    {
        "FileMetaInformationVersion",
        "MediaStorageSOPClassUID",
        "MediaStorageSOPInstanceUID",
        "TransferSyntaxUID",
        "ImplementationClassUID",
        "ImplementationVersionName",
    }
)
CURVE_OVERLAY_GROUPS = (0x50, 0x60)  # 50xx curves, 60xx overlays: may hold text
DICOM_SEXES = ("M", "F", "O")
DEID_METHOD = "VaiPacs Safe Harbor: no DOB, age band, pseudonym, UIDs remapped"


def remapUid(keyword, value) -> str:
    """Instance UIDs -> export UIDs; well-known ones (SOP classes, syntaxes) stay."""
    if keyword in DICOM_KEEP_UIDS or keyword.endswith("ClassUID"):
        return value
    uid = UID(str(value).strip())
    return value if uid.name != str(uid) else exportUid(uid)


def scrubDataset(ds):
    """Apply the removal, date and UID rules to ds and every nested sequence item."""
    for tag in list(ds.keys()):
        elem = ds[tag]
        if (
            elem.keyword in DICOM_REMOVE_KEYWORDS
            or elem.VR in DICOM_REMOVE_VRS
            or tag.group >> 8 in CURVE_OVERLAY_GROUPS
        ):
            del ds[tag]
        elif elem.VR == "SQ":
            for item in elem.value or []:
                scrubDataset(item)
        elif elem.VR == "DA":
            text = str(elem.value or "")
            if elem.keyword in DICOM_YEAR_DATES and text[:4].isdigit():
                elem.value = f"{text[:4]}0101"  # the year only
            else:
                del ds[tag]
        elif elem.VR == "UI" and elem.value:
            if elem.VM > 1:
                elem.value = [remapUid(elem.keyword, value) for value in elem.value]
            else:
                elem.value = remapUid(elem.keyword, elem.value)


def deidentifyDicom(ds, identity):
    """
    De-identifies ds (a pydicom Dataset) in place and returns it. identity (from the
    share token's manifest): patient_name (PN "Family^Given" pseudonym),
    patient_id (pseudonym code), patient_age (DICOM AS, "090Y" for 90+),
    patient_sex, accession (export accession, "" for the comparison study),
    study_description, series_description (scrubbed), study_uid / series_uid /
    sop_uid (the manifest's export UIDs). Removes private tags, curves and
    overlays, every birth-date tag, person name, free text, time and identifier
    tag; keeps four study dates as YYYY0101; remaps all other instance UIDs.
    Pixel data is untouched: burned-in images are never sent.
    """
    ds.remove_private_tags()
    scrubDataset(ds)
    meta = getattr(ds, "file_meta", None)
    if meta is not None:
        for tag in list(meta.keys()):
            if meta[tag].keyword not in FILE_META_KEEP:
                del meta[tag]
    ds.PatientName = identity["patient_name"]
    ds.PatientID = identity["patient_id"]
    ds.PatientAge = identity["patient_age"]
    sex = identity.get("patient_sex")
    ds.PatientSex = sex if sex in DICOM_SEXES else ""
    ds.AccessionNumber = identity.get("accession", "")
    ds.StudyDescription = identity.get("study_description", "")
    ds.SeriesDescription = identity.get("series_description", "")
    ds.StudyID = ""  # type 2: present, empty
    ds.ReferringPhysicianName = ""  # type 2
    for keyword, key in (
        ("StudyInstanceUID", "study_uid"),
        ("SeriesInstanceUID", "series_uid"),
        ("SOPInstanceUID", "sop_uid"),
    ):
        if identity.get(key):
            setattr(ds, keyword, identity[key])
    if meta is not None and "SOPInstanceUID" in ds:
        meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = DEID_METHOD
    return ds


def findDobLeaks(ds, birth_date) -> list[str]:
    """
    Tags ("(gggg,eeee) Keyword") of ds or its file meta that still are a birth tag
    or hold the date of birth as text (YYYYMMDD or ISO), sequences included: []
    when clean. For tests and checks; never returns a value.
    """
    needles = (birth_date.strftime("%Y%m%d"), birth_date.isoformat())
    leaks = []

    def visit(dataset):
        for elem in dataset:
            if elem.VR == "SQ":
                for item in elem.value or []:
                    visit(item)
            elif elem.keyword in DICOM_DOB_KEYWORDS or (
                not isinstance(elem.value, bytes)
                and any(needle in str(elem.value) for needle in needles)
            ):
                leaks.append(f"{elem.tag} {elem.keyword}")

    visit(ds)
    if getattr(ds, "file_meta", None) is not None:
        visit(ds.file_meta)
    return leaks
