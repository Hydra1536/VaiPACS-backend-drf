"""deidentifyDicom: no date of birth or other identifier survives in the shared DICOM
(owner rule 2026-12-01: no part of the DOB leaves VaiPacs). Synthetic data only."""

import io
from datetime import date

import pydicom
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import UID

from app_exchange.deid import deidentifyDicom, findDobLeaks
from app_exchange.utils import exportUid
from app_imaging.synthetic.dicomio import datasetToBytes
from app_imaging.test_utils import NAME_MARKER, makeDataset

BIRTH = date(1962, 3, 4)
IDENTITY = {
    "patient_name": "Falcon^Amber",
    "patient_id": "PSN-7K3Q-2M",
    "patient_age": "090Y",
    "patient_sex": "F",
    "accession": "EXP-4H8D2K",
    "study_description": "MRI Brain stroke protocol",
    "series_description": "AX DWI",
    "study_uid": exportUid("synthetic-study"),
    "series_uid": exportUid("synthetic-series"),
    "sop_uid": exportUid("synthetic-sop"),
}


def makePlantedDataset():
    """A synthetic file with the DOB and other identifiers planted everywhere."""
    ds = makeDataset(
        patient_id="MRN-T-00917",
        PatientBirthDate="19620304",
        PatientBirthTime="101500",
        OtherPatientIDs="OLD-00917",
        PatientAge="064Y",
        PatientSex="F",
        StudyDate="20261130",
        StudyTime="101500",
        AccessionNumber="ACC-20261130-0007",
        InstitutionName="Synthetic General",
        ReferringPhysicianName="Doe^Synthetic",
        StudyDescription=f"MRI for {NAME_MARKER}",
        ImageComments="DOB 1962-03-04",
    )
    nested = Dataset()
    nested.PatientBirthDate = "19620304"
    nested.ReferencedSOPInstanceUID = ds.SOPInstanceUID
    nested.ReferencedSOPClassUID = ds.SOPClassUID
    ds.ReferencedImageSequence = Sequence([nested])
    ds.add_new(0x00090010, "LO", "SYNTHETIC CREATOR")
    ds.add_new(0x00091010, "LO", "19620304")  # a private tag holding the DOB
    return ds


def test_no_birth_date_or_identifier_survives():
    ds = makePlantedDataset()
    original_sop = ds.SOPInstanceUID
    sop_class = ds.SOPClassUID
    assert findDobLeaks(ds, BIRTH)  # the helper sees the planted values

    deidentifyDicom(ds, IDENTITY)
    stored = datasetToBytes(ds)
    copy = pydicom.dcmread(io.BytesIO(stored))

    for dataset in (ds, copy):
        assert findDobLeaks(dataset, BIRTH) == []
    for text in (b"19620304", b"1962-03-04", NAME_MARKER.encode(), b"MRN-T-00917"):
        assert text not in stored
    assert str(copy.PatientName) == "Falcon^Amber"
    assert copy.PatientID == "PSN-7K3Q-2M"
    assert copy.PatientAge == "090Y" and copy.PatientSex == "F"
    assert copy.AccessionNumber == "EXP-4H8D2K"
    assert copy.StudyDate == "20260101" and "StudyTime" not in copy
    assert "InstitutionName" not in copy and "ImageComments" not in copy
    assert "OtherPatientIDs" not in copy and copy.ReferringPhysicianName == ""
    assert not any(element.tag.is_private for element in copy.iterall())
    assert copy.SOPInstanceUID == IDENTITY["sop_uid"]
    assert copy.file_meta.MediaStorageSOPInstanceUID == IDENTITY["sop_uid"]
    assert copy.StudyInstanceUID == IDENTITY["study_uid"]
    assert copy.SOPClassUID == sop_class  # well-known UIDs stay
    (item,) = copy.ReferencedImageSequence
    assert item.ReferencedSOPInstanceUID == exportUid(original_sop)
    assert copy.PatientIdentityRemoved == "YES"


def test_export_uid_is_deterministic_and_valid():
    uid = exportUid("1.2.826.0.1.3680043.8.498.1")

    assert uid == exportUid("1.2.826.0.1.3680043.8.498.1")
    assert uid != exportUid("1.2.826.0.1.3680043.8.498.2")
    assert uid.startswith("2.25.") and len(uid) <= 64
    assert UID(uid).is_valid
