"""Self-check: python -m app_imaging.synthetic.selfcheck [--preview] [--seed N]

Builds one study (slices=6), writes it to a temp dir, re-reads files with pydicom
and asserts shapes and UIDs. --preview also writes a mid-slice PNG per series to
backend/.cache/preview/ (windowed like the VaiPacs PNG renderer).
"""

from __future__ import annotations

import argparse
import tempfile
import time
from pathlib import Path

import numpy as np
import pydicom
from PIL import Image

from . import CORRUPT_KINDS, SLOTS, buildStudy, corrupt, datasetToBytes, loadBrainModel
from .model import DEFAULT_CACHE_DIR


def _windowed(ds: pydicom.Dataset) -> Image.Image:
    px = ds.pixel_array.astype(np.float32)
    lo = float(ds.WindowCenter) - float(ds.WindowWidth) / 2
    out = np.clip((px - lo) / float(ds.WindowWidth) * 255, 0, 255).astype(np.uint8)
    return Image.fromarray(out)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--slices", type=int, default=6)
    parser.add_argument("--lesion", default="auto")
    args = parser.parse_args()

    t0 = time.perf_counter()
    model = loadBrainModel()
    t1 = time.perf_counter()
    study = buildStudy(
        model,
        patient_id="SYN-000001",
        patient_name="SYNTHETIC^DEMO",
        patient_birth_date="19700101",
        patient_sex="O",
        accession_number="SYN-ACC-0001",
        study_date="20260101",
        seed=args.seed,
        slices=args.slices,
        lesion=args.lesion,
    )
    t2 = time.perf_counter()

    sop_uids = set()
    with tempfile.TemporaryDirectory() as tmp:
        for slot, datasets in study.items():
            assert [ds.InstanceNumber for ds in datasets] == list(
                range(1, len(datasets) + 1)
            )
            for ds in datasets:
                path = Path(tmp) / slot / f"{ds.InstanceNumber:03d}.dcm"
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(datasetToBytes(ds))
                sop_uids.add(ds.SOPInstanceUID)
            back = pydicom.dcmread(path)
            assert back.pixel_array.shape == (back.Rows, back.Columns) == (256, 256)
            assert back.SOPInstanceUID == datasets[-1].SOPInstanceUID
            assert back.StudyInstanceUID == datasets[0].StudyInstanceUID
            assert path.read_bytes()[128:132] == b"DICM"
    total = sum(len(v) for v in study.values())
    assert len(sop_uids) == total, "duplicate SOPInstanceUID"
    one = study["comparison"][0]
    for kind in CORRUPT_KINDS:
        bad = pydicom.dcmread(
            pydicom.filebase.DicomBytesIO(datasetToBytes(corrupt(one, kind)))
        )
        assert bad.SOPInstanceUID != one.SOPInstanceUID
    t3 = time.perf_counter()

    print(f"source: {model.source} ({model.message})")
    for slot in SLOTS:
        descs = sorted({ds.SeriesDescription for ds in study[slot]})
        print(f"  {slot:<11} {len(study[slot]):>3} images  {', '.join(descs)}")
    print(f"load {t1 - t0:.2f}s  build {t2 - t1:.2f}s  write/verify {t3 - t2:.2f}s")

    if args.preview:
        out = DEFAULT_CACHE_DIR.parent / "preview"
        out.mkdir(parents=True, exist_ok=True)
        for slot, datasets in study.items():
            for desc in dict.fromkeys(ds.SeriesDescription for ds in datasets):
                group = [ds for ds in datasets if ds.SeriesDescription == desc]
                name = f"{slot}_{desc.replace(' ', '_')}.png"
                _windowed(group[len(group) // 2]).save(out / name)
        print(f"previews in {out}")


if __name__ == "__main__":
    main()
