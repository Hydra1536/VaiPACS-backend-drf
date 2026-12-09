"""A cheap head-shaped phantom study (no download, no anatomy) for the import-ready
sample commands (make_sample_study, make_test_bundles). Explicit VR Little Endian,
256x256 MONOCHROME2, 12 bits stored, MR Image Storage."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import (
    PYDICOM_IMPLEMENTATION_UID,
    ExplicitVRLittleEndian,
    MRImageStorage,
    generate_uid,
)

from .dicomio import datasetToBytes

SIZE = 256
PIXEL_MM = 0.9
SPACING_MM = 6.0
THICK_MM = 5.0


def makePixels(series_index, slice_index) -> np.ndarray:
    """A head-shaped phantom: skull ring, a left-right gradient brain and a
    ventricle that grows with the slice. 12 bits stored, no anatomy, no download."""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE].astype(np.float64)
    radius = ((xx - 128) / 100) ** 2 + ((yy - 128) / 120) ** 2
    ventricle = ((xx - 128) / (12 + 4 * slice_index)) ** 2 + ((yy - 120) / 30) ** 2
    pixels = np.zeros((SIZE, SIZE))
    pixels[radius <= 1] = 1800
    brain = radius <= 0.8
    pixels[brain] = 500 + 100 * series_index + 4 * xx[brain]
    pixels[ventricle <= 1] = 200 + 50 * series_index
    return np.clip(pixels, 0, 4095).astype("<u2")


def makeDataset(fields, series, slice_index) -> FileDataset:
    """One slice: `fields` (study level) + `series` (needs SeriesNumber) tags."""
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = PYDICOM_IMPLEMENTATION_UID
    ds = FileDataset("", Dataset(), file_meta=meta, preamble=b"\0" * 128)
    for keyword, value in {**fields, **series}.items():
        setattr(ds, keyword, value)
    z = round(slice_index * SPACING_MM, 3)
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.InstanceNumber = slice_index + 1
    ds.ImagePositionPatient = [-(SIZE - 1) / 2 * PIXEL_MM] * 2 + [z]
    ds.ImageOrientationPatient = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
    ds.SliceLocation = z
    ds.SliceThickness = THICK_MM
    ds.SpacingBetweenSlices = SPACING_MM
    ds.PixelSpacing = [PIXEL_MM, PIXEL_MM]
    ds.Rows = ds.Columns = SIZE
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.WindowCenter, ds.WindowWidth = 1100, 2200
    ds.RescaleIntercept, ds.RescaleSlope = 0, 1
    ds.BurnedInAnnotation = "NO"
    ds.PixelData = makePixels(series["SeriesNumber"], slice_index).tobytes()
    return ds


def makeSeries(number, description) -> dict:
    return {
        "SeriesInstanceUID": generate_uid(),
        "SeriesNumber": number,
        "SeriesDescription": description,
    }


def writeStudy(out: Path, fields, plan, file_glob) -> tuple[int, int]:
    """`plan` is [(SeriesDescription, slices)]: one flat folder of
    SE<nn>_IM<nnnn>.dcm (old files matching `file_glob` are replaced first).
    Returns (series, files)."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob(file_glob):
        old.unlink()
    files = 0
    for number, (description, slices) in enumerate(plan, start=1):
        series = makeSeries(number, description)
        for slice_index in range(slices):
            ds = makeDataset(fields, series, slice_index)
            name = f"SE{number:02d}_IM{slice_index + 1:04d}.dcm"
            (out / name).write_bytes(datasetToBytes(ds))
            files += 1
    return len(plan), files


def studyFields(mrn, name, sex, accession, study_date, description) -> dict:
    """Study-level tags (synthetic; no date of birth). study_date is YYYYMMDD."""
    return {
        "PatientID": mrn,
        "PatientName": name,
        "PatientSex": sex,
        "AccessionNumber": accession,
        "StudyInstanceUID": generate_uid(),
        "FrameOfReferenceUID": generate_uid(),
        "StudyDate": study_date,
        "SeriesDate": study_date,
        "StudyTime": "090000",
        "StudyID": "1",
        "StudyDescription": description,
        "Modality": "MR",
        "Manufacturer": "VaiPacs Synthetic",
        "BodyPartExamined": "BRAIN",
        "ImageType": ["ORIGINAL", "PRIMARY", "M", "NONE"],
        "ImageComments": "Synthetic phantom image; not a real patient",
    }
