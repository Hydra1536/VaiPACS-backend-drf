"""Serialise synthetic datasets and make deliberately bad copies for reject cases."""

from __future__ import annotations

import copy
import io

import numpy as np
from PIL import Image, ImageDraw
from pydicom.dataset import Dataset
from pydicom.encaps import encapsulate
from pydicom.uid import JPEG2000Lossless, generate_uid

CORRUPT_KINDS = (
    "burned_in",
    "monochrome1",
    "multi_frame",
    "wrong_patient",
    "jpeg2000_syntax",
)


def datasetToBytes(ds: Dataset) -> bytes:
    """Encode as a DICOM Part 10 file (128-byte preamble + "DICM" + file meta)."""
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def corrupt(ds: Dataset, kind: str) -> Dataset:
    """Return a copy of `ds` broken in one way, with a new SOPInstanceUID.

    burned_in: BurnedInAnnotation YES plus text drawn into the pixels.
    monochrome1: inverted pixels labelled MONOCHROME1 (should display the same).
    multi_frame: NumberOfFrames 2 (the frame duplicated).
    wrong_patient: a different PatientID.
    jpeg2000_syntax: TransferSyntaxUID says JPEG 2000 but the native pixel bytes are
        kept, wrapped as one encapsulated fragment (pydicom will not write them
        otherwise); processing must reject the syntax before decoding.
    """
    if kind not in CORRUPT_KINDS:
        raise ValueError(f"unknown corrupt kind {kind!r}")
    out = copy.deepcopy(ds)
    out.SOPInstanceUID = out.file_meta.MediaStorageSOPInstanceUID = generate_uid()
    pixels = np.frombuffer(out.PixelData, "<u2").reshape(out.Rows, out.Columns)
    top = (1 << int(out.BitsStored)) - 1
    if kind == "burned_in":
        mask = Image.new("L", (out.Columns, out.Rows))
        ImageDraw.Draw(mask).text(
            (6, 6), "SYNTHETIC DEMO  ID 000000  01/01/2000", fill=255
        )
        pixels = np.where(np.asarray(mask) > 0, top, pixels).astype("<u2")
        out.PixelData = pixels.tobytes()
        out.BurnedInAnnotation = "YES"
    elif kind == "monochrome1":
        out.PixelData = (top - pixels).astype("<u2").tobytes()
        out.PhotometricInterpretation = "MONOCHROME1"
        out.WindowCenter = top - int(out.WindowCenter)
    elif kind == "multi_frame":
        out.NumberOfFrames = 2
        out.PixelData = out.PixelData * 2
    elif kind == "wrong_patient":
        out.PatientID = f"MISMATCH-{out.PatientID}"[:64]
    else:
        out.file_meta.TransferSyntaxUID = JPEG2000Lossless
        out.PixelData = encapsulate([out.PixelData])
        out["PixelData"].VR = "OB"
        out["PixelData"].is_undefined_length = True
    return out
