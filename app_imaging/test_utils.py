"""Helpers for the imaging tests. Synthetic data only: tiny in-memory DICOM files."""

import io
import uuid

import numpy as np
import pydicom
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import (
    PYDICOM_IMPLEMENTATION_UID,
    ExplicitVRLittleEndian,
    JPEGBaseline8Bit,
    MRImageStorage,
    generate_uid,
)

from app_imaging.enums import PROCEDURE_SERIES, InstanceStatusEnum
from app_imaging.models import Instance, Series, Study
from app_imaging.synthetic.dicomio import datasetToBytes
from app_imaging.utils import createStudyForOrder, getStorageKey
from app_ris.test_utils import makeOrder

NAME_MARKER = "ZZNAMEMARKER"  # planted in PatientName / file names; must never leak


def makePixels(rows=32, cols=32) -> np.ndarray:
    """Left-to-right ramp 0..4000 (uint16), so window and inversion are checkable."""
    return np.tile(np.linspace(0, 4000, cols).astype("<u2"), (rows, 1))


def makeDataset(
    patient_id="MRN000001",
    rows=32,
    cols=32,
    instance_number=1,
    sop_uid=None,
    study_uid=None,
    pixels=None,
    **overrides,
) -> FileDataset:
    """A valid single-frame MONOCHROME2 MR dataset. An override of None removes the tag."""
    sop_uid = sop_uid or generate_uid()
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = sop_uid
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = PYDICOM_IMPLEMENTATION_UID
    ds = FileDataset("", Dataset(), file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = study_uid or generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.PatientID = patient_id
    ds.PatientName = f"{NAME_MARKER}^Synthetic"
    ds.Modality = "MR"
    ds.InstanceNumber = instance_number
    ds.Rows, ds.Columns = rows, cols
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
    ds.PixelSpacing = [0.5, 0.25]
    ds.PixelData = (
        (makePixels(rows, cols) if pixels is None else pixels).astype("<u2").tobytes()
    )
    for key, value in overrides.items():
        if value is None:
            if key in ds:
                delattr(ds, key)
        else:
            setattr(ds, key, value)
    return ds


def makeDicomBytes(**kwargs) -> bytes:
    """DICOM Part 10 bytes (see makeDataset for the arguments)."""
    return datasetToBytes(makeDataset(**kwargs))


def makeFakeDicomBytes(payload=b"not a dicom body", size=None) -> bytes:
    """Passes the upload check (128 bytes + DICM) but is not parseable."""
    data = b"\0" * 128 + b"DICM" + payload
    return data if size is None else data.ljust(size, b"\0")


def makePng(size=(8, 8), shade=100) -> bytes:
    buffer = io.BytesIO()
    Image.new("L", size, shade).save(buffer, format="PNG")
    return buffer.getvalue()


def makeStudy(patient, created_by, day=None, tagged=True, **order_overrides):
    """An order inserted directly (no signal) plus its study; tagged=True also
    adds one tagged series per expected slot (6 for the default mri_brain_stroke),
    as if uploaded and tagged."""
    order = makeOrder(patient, created_by, day=day, **order_overrides)
    study = createStudyForOrder(order)
    if tagged:
        for position, (slot, label) in enumerate(
            PROCEDURE_SERIES[order.procedure], start=1
        ):
            makeSeries(study, slot=slot, description=label, display_order=position)
    return study


def makeSeries(study, **fields):
    """A series row (untagged unless `slot` is given) with a fresh UID."""
    fields.setdefault("series_instance_uid", generate_uid())
    fields.setdefault("modality", "MR")
    fields.setdefault("display_order", study.series.count() + 1)
    return Series.objects.create(study=study, **fields)


def getSeries(study, slot="stroke"):
    return study.series.get(slot=slot)


def makeInstance(
    series, user, status=InstanceStatusEnum.READY.value, sort_key=1, **overrides
):
    """An Instance row with stored DICOM bytes (instance.dicom_bytes). Ready ones
    also get a stored thumbnail (instance.thumb_bytes)."""
    instance_id = uuid.uuid4()
    ready = status == InstanceStatusEnum.READY.value
    dicom, thumb = makeDicomBytes(rows=8, cols=8), makePng(size=(4, 4), shade=200)
    fields = {
        "id": instance_id,
        "series": series,
        "study": series.study,
        "dicom_key": default_storage.save(
            getStorageKey(series, instance_id, "dcm"), ContentFile(dicom)
        ),
        "sha256": "0" * 64,
        "size_bytes": 132,
        "status": status,
        "sort_key": sort_key,
        "instance_number": sort_key,
        "uploaded_by": user,
    }
    if ready:
        fields.update(
            sop_instance_uid=generate_uid(),
            rows=8,
            columns=8,
            thumb_key=default_storage.save(
                getStorageKey(series, instance_id, "thumb.png"), ContentFile(thumb)
            ),
        )
    fields.update(overrides)
    instance = Instance.objects.create(**fields)
    instance.dicom_bytes, instance.thumb_bytes = dicom, thumb
    return instance


def importFile(client, content, name="scan.dcm"):
    """POST one file to Import, the only way images come in (2026-12-04)."""
    return client.post(
        reverse("app_imaging:v1:admin-import"),
        {"file": SimpleUploadedFile(name, content, content_type="application/dicom")},
        format="multipart",
    )


def uploadFile(client, study_id, content, name="scan.dcm"):
    """Import a file into this study: a readable DICOM file without an
    AccessionNumber gets the study's order accession first, so it matches. Other
    bytes go as they are (the import rejects them)."""
    try:
        dataset = pydicom.dcmread(io.BytesIO(content))
    except Exception:
        dataset = None
    # junk after "DICM" can still "read": no SOP file meta means not a DICOM file
    if dataset is not None and not dataset.file_meta.get("MediaStorageSOPInstanceUID"):
        dataset = None
    if dataset is not None and not dataset.get("AccessionNumber"):
        dataset.AccessionNumber = Study.objects.get(pk=study_id).order.accession_number
        content = datasetToBytes(dataset)
    return importFile(client, content, name)


def readStored(key) -> bytes:
    with default_storage.open(key, "rb") as stored:
        return stored.read()


def storedFileNames() -> list[str]:
    """Every stored file's relative path (to grep for leaked names)."""
    found, stack = [], [""]
    while stack:
        directory = stack.pop()
        try:
            dirs, files = default_storage.listdir(directory)
        except FileNotFoundError:  # nothing stored yet: the media dir doesn't exist
            continue
        stack += [f"{directory}{d}/" for d in dirs]
        found += [f"{directory}{f}" for f in files]
    return found


def makeMultiframeBytes(
    frames=8, encapsulated=False, rows=16, cols=16, **kwargs
) -> bytes:
    """A multi-frame file. Uncompressed by default (accepted); encapsulated=True
    makes a JPEG Baseline multi-frame file (rejected: multiframe_not_supported)."""
    stack = np.stack(
        [(makePixels(rows, cols) + index * 10).astype("<u2") for index in range(frames)]
    )
    ds = makeDataset(rows=rows, cols=cols, NumberOfFrames=frames, **kwargs)
    if not encapsulated:
        ds.PixelData = stack.tobytes()
        return datasetToBytes(ds)
    jpegs = []
    for frame in stack:
        buffer = io.BytesIO()
        Image.fromarray((frame // 16).astype("uint8")).save(buffer, format="JPEG")
        jpegs.append(buffer.getvalue())
    ds.file_meta.TransferSyntaxUID = JPEGBaseline8Bit
    ds.PixelData = encapsulate(jpegs)
    ds["PixelData"].VR = "OB"
    ds["PixelData"].is_undefined_length = True
    return datasetToBytes(ds)
