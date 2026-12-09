"""Contrast synthesis, slice geometry and DICOM assembly for one synthetic MR study."""

from __future__ import annotations

import datetime as dt

import numpy as np
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import (
    PYDICOM_IMPLEMENTATION_UID,
    ExplicitVRLittleEndian,
    MRImageStorage,
    generate_uid,
)

from .model import (
    CSF,
    DURA,
    FAT,
    FAT2,
    GM,
    MARROW,
    MUSCLE,
    SKIN,
    VESSEL,
    WM,
    BrainModel,
)

SLOTS = ("stroke", "contrast", "hemorrhage", "comparison", "edema", "vessels")
LESION_CHOICES = ("auto", "none", "left", "right")

# Pseudo-labels added per study on top of the 12 BrainWeb labels.
DEEP_GM, LESION_GM, LESION_WM, PERIVENT, WMH, BLEED = range(12, 18)

ROWS = COLS = 256
PIXEL_MM = 0.9
SPACING_MM = 6.0
THICK_MM = 5.0
AXIAL_CENTER_MM = 15.0  # slab centre above the brain bounding-box centre
PLANE_LIFT_MM = (
    20.0  # SAG/COR centre raised so the model's cut-off base sits low in frame
)
MAX_STORED = 4095  # BitsStored 12

# Tissue parameters per label at ~1.5 T: T1, T2, T2* (ms), PD, ADC (1e-3 mm^2/s).
_BASE = np.array(
    [
        [1, 1, 1, 0.0, 0.0],  # background
        [4000, 2000, 400, 1.0, 3.0],  # CSF
        [1000, 100, 60, 0.8, 0.8],  # grey matter
        [650, 80, 50, 0.7, 0.7],  # white matter
        [260, 80, 40, 0.9, 0.05],  # fat
        [900, 50, 30, 0.7, 1.4],  # muscle
        [1000, 60, 35, 0.75, 1.2],  # muscle/skin
        [300, 1, 1, 0.05, 0.3],  # skull
        [1400, 200, 8, 0.9, 2.5],  # vessels (deoxygenated: short T2*)
        [500, 70, 40, 0.75, 1.0],  # around fat
        [1000, 50, 30, 0.6, 1.0],  # dura
        [400, 70, 30, 0.6, 0.3],  # bone marrow
    ]
)
T1, T2, T2S, PD, ADC = range(5)


def _tissueTable(t2_gain: float) -> np.ndarray:
    """18-row parameter table: the 12 tissues plus this study's pseudo-labels."""
    p = np.vstack([_BASE, np.zeros((6, 5))])
    p[DEEP_GM] = p[GM] * [1, 0.85, 0.55, 1, 1]  # iron in the basal ganglia
    p[LESION_GM] = p[GM] * [1.1, t2_gain, 1, 1.05, 1]
    p[LESION_WM] = p[WM] * [1.1, t2_gain, 1, 1.05, 1]
    p[PERIVENT] = p[WM] * [1.1, 1.35, 1, 1.03, 1.2]
    p[WMH] = p[WM] * [1.15, 1.6, 1, 1.05, 1.3]
    p[BLEED] = p[WM] * [1, 0.5, 0.08, 1, 1]  # haemosiderin
    return p


def _spinEcho(p: np.ndarray, tr: float, te: float) -> np.ndarray:
    return p[:, PD] * (1 - np.exp(-tr / p[:, T1])) * np.exp(-te / p[:, T2])


def _flowVoid(lut: np.ndarray, factor: float = 0.08) -> np.ndarray:
    lut[VESSEL] *= factor
    return lut


def _lutT1(p: np.ndarray) -> np.ndarray:
    return _flowVoid(_spinEcho(p, 500, 12), 0.15)


def _lutT2(p: np.ndarray) -> np.ndarray:
    return _flowVoid(_spinEcho(p, 4000, 100))


def _lutFlair(p: np.ndarray) -> np.ndarray:
    tr, ti, te = 9000, 2500, 120
    inv = np.abs(1 - 2 * np.exp(-ti / p[:, T1]) + np.exp(-tr / p[:, T1]))
    return _flowVoid(p[:, PD] * inv * np.exp(-te / p[:, T2]))


def _lutSwan(p: np.ndarray) -> np.ndarray:
    return p[:, PD] * (1 - np.exp(-3000 / p[:, T1])) * np.exp(-40 / p[:, T2S])


def _lutT1Post(p: np.ndarray) -> np.ndarray:
    p = p.copy()
    p[VESSEL, T1], p[DURA, T1] = 200, 350  # gadolinium T1 shortening
    p[[MUSCLE, SKIN], T1] *= 0.85
    tr, te, flip = 8.0, 3.0, np.deg2rad(12)
    e1 = np.exp(-tr / p[:, T1])
    return (
        p[:, PD]
        * np.sin(flip)
        * (1 - e1)
        / (1 - np.cos(flip) * e1)
        * np.exp(-te / p[:, T2S])
    )


def _lutDwi(p: np.ndarray, gain: float) -> np.ndarray:
    lut = _spinEcho(p, 5000, 90) * np.exp(-1.0 * p[:, ADC])  # b = 1000 s/mm^2
    lut[[FAT, FAT2, MARROW]] *= 0.1  # fat suppression
    lut[[LESION_GM, LESION_WM]] = lut[[GM, WM]] * gain
    return _flowVoid(lut)


def _lutAdc(p: np.ndarray, factor: float) -> np.ndarray:
    lut = p[:, ADC] * 1000.0  # stored in 1e-6 mm^2/s
    lut[[LESION_GM, LESION_WM]] = lut[[GM, WM]] * factor
    return lut


_SEQ = {
    "dwi": dict(
        ScanningSequence="EP",
        SequenceVariant=["SK", "SP"],
        RepetitionTime=5000,
        EchoTime=90,
        ImageType=["ORIGINAL", "PRIMARY", "DIFFUSION", "TRACEW"],
    ),
    "adc": dict(
        ScanningSequence="EP",
        SequenceVariant=["SK", "SP"],
        RepetitionTime=5000,
        EchoTime=90,
        ImageType=["DERIVED", "PRIMARY", "DIFFUSION", "ADC"],
    ),
    "t1post": dict(
        ScanningSequence="GR",
        SequenceVariant="SP",
        MRAcquisitionType="3D",
        RepetitionTime=8,
        EchoTime=3,
        FlipAngle=12,
        ContrastBolusAgent="GADOLINIUM",
        ImageType=["DERIVED", "SECONDARY", "MPR"],
    ),
    "swan": dict(
        ScanningSequence="GR",
        SequenceVariant="SP",
        RepetitionTime=40,
        EchoTime=40,
        FlipAngle=15,
    ),
    "t1": dict(
        ScanningSequence="SE", SequenceVariant="NONE", RepetitionTime=500, EchoTime=12
    ),
    "flair": dict(
        ScanningSequence=["SE", "IR"],
        SequenceVariant="SK",
        RepetitionTime=9000,
        EchoTime=120,
        InversionTime=2500,
    ),
    "t2": dict(
        ScanningSequence="SE", SequenceVariant="SK", RepetitionTime=4000, EchoTime=100
    ),
}

# plane -> (row direction, column direction, normal) in patient LPS
_PLANES = {
    "AX": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "SAG": ((0, 1, 0), (0, 0, -1), (-1, 0, 0)),
    "COR": ((1, 0, 0), (0, 0, -1), (0, 1, 0)),
}


def _blur(arr: np.ndarray, sigma: float, axes: tuple[int, ...]) -> np.ndarray:
    """Separable Gaussian blur with edge padding (numpy only)."""
    radius = max(1, int(np.ceil(2.5 * sigma)))
    k = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    k /= k.sum()
    out = arr.astype(np.float32)
    for ax in axes:
        pad = [(0, 0)] * out.ndim
        pad[ax] = (radius, radius)
        padded = np.pad(out, pad, mode="edge")
        n = out.shape[ax]
        out = sum(
            w * np.take(padded, np.arange(t, t + n), axis=ax) for t, w in enumerate(k)
        )
    return out


def _trilinear(
    vol: np.ndarray, k: np.ndarray, j: np.ndarray, i: np.ndarray
) -> np.ndarray:
    """Sample vol[k, j, i] at fractional indices; 0 outside the volume."""
    nz, ny, nx = vol.shape
    k0, j0, i0 = np.floor(k), np.floor(j), np.floor(i)
    fk, fj, fi = k - k0, j - j0, i - i0
    inside = (
        (k0 >= 0)
        & (k0 < nz - 1)
        & (j0 >= 0)
        & (j0 < ny - 1)
        & (i0 >= 0)
        & (i0 < nx - 1)
    )
    k0 = np.clip(k0, 0, nz - 2).astype(np.int64)
    j0 = np.clip(j0, 0, ny - 2).astype(np.int64)
    i0 = np.clip(i0, 0, nx - 2).astype(np.int64)
    flat = vol.ravel()
    base = (k0 * ny + j0) * nx + i0
    out = np.zeros(k.shape, np.float32)
    for dk in (0, 1):
        wk = fk if dk else 1 - fk
        for dj in (0, 1):
            wj = fj if dj else 1 - fj
            for di in (0, 1):
                wi = fi if di else 1 - fi
                out += wk * wj * wi * flat[base + (dk * ny + dj) * nx + di]
    return out * inside


class _Anatomy:
    """One study's patient: labels with pseudo-labels, pose and lesion."""

    def __init__(self, model: BrainModel, rng: np.random.Generator, lesion: str):
        # RAS -> LPS index order: axes (z S+, y P+, x L+); 1 mm voxels.
        lab = np.ascontiguousarray(model.labels[:, ::-1, ::-1])
        brain = (lab == GM) | (lab == WM)
        ext = [np.flatnonzero(brain.any(axis=a)) for a in ((1, 2), (0, 2), (0, 1))]
        self.center = np.array([(e[0] + e[-1]) / 2 for e in ext])  # (k, j, i)
        ck, cj, ci = np.round(self.center).astype(int)

        # central box (|X|<=35, |Y|<=45, |Z|<=35 mm) for deep structures
        box = (
            slice(ck - 35, ck + 36),
            slice(cj - 45, cj + 46),
            slice(ci - 35, ci + 36),
        )
        crop = lab[box]
        zz, yy, xx = np.ogrid[-35:36, -45:46, -35:36]
        vent = (crop == CSF) & (np.abs(xx) < 25)
        # deep nuclei: grey matter well away from CSF (cortex always touches CSF)
        csf_near = _blur(~np.isin(crop, (GM, WM)), 2.0, (0, 1, 2))
        central = ((xx / 30) ** 2 + (yy / 32) ** 2 < 1) & (zz > -15) & (zz < 15)
        crop[(crop == GM) & (csf_near < 0.03) & central] = DEEP_GM
        crop[(crop == WM) & (_blur(vent, 1.0, (0, 1, 2)) > 0.12)] = PERIVENT

        parenchyma = np.flatnonzero((crop == WM) | (crop == GM) | (crop == DEEP_GM))
        wm_idx = np.flatnonzero(crop == WM)
        for _ in range(rng.integers(2, 7)):  # small white-matter hyperintensities
            self._blob(
                crop, rng.choice(wm_idx), rng.uniform(1.5, 3.0, 3), (WM, PERIVENT), WMH
            )
        for _ in range(rng.integers(3, 9)):  # microbleeds
            self._blob(
                crop, rng.choice(parenchyma), [rng.uniform(1.0, 1.6)] * 3, None, BLEED
            )
        if rng.random() < 0.35:  # one larger haemorrhage
            self._blob(
                crop, rng.choice(parenchyma), rng.uniform(3.5, 6.0, 3), None, BLEED
            )

        side = lesion if lesion != "auto" else ("none" if rng.random() < 0.2 else "")
        if side == "":
            side = "left" if rng.random() < 0.5 else "right"
        self.lesion_side = side
        if side != "none":  # MCA-territory infarct; patient left is +X in LPS
            sign = 1 if side == "left" else -1
            c = np.array(
                [rng.uniform(-5, 20), rng.uniform(-20, 15), sign * rng.uniform(28, 42)]
            )
            r = rng.uniform(8, 20, 3)
            r[2] = min(r[2], abs(c[2]) - 8)
            self._lesion(lab, self.center + c, r, rng)

        self.labels = lab
        self.t2_gain = rng.uniform(1.3, 1.6)
        self.dwi_gain = rng.uniform(1.8, 2.4)
        self.adc_factor = rng.uniform(0.4, 0.6)
        yaw, roll = np.deg2rad(rng.uniform(-4, 4, 2))
        rz = np.array(
            [[np.cos(yaw), -np.sin(yaw), 0], [np.sin(yaw), np.cos(yaw), 0], [0, 0, 1]]
        )
        ry = np.array(
            [
                [np.cos(roll), 0, np.sin(roll)],
                [0, 1, 0],
                [-np.sin(roll), 0, np.cos(roll)],
            ]
        )
        self.rot = rz @ ry  # patient -> anatomy
        self.shift = rng.uniform(-6, 6, 3)
        self.scale = rng.uniform(0.94, 1.06)

    @staticmethod
    def _blob(crop: np.ndarray, flat_idx: np.integer, radii, only, label: int) -> None:
        c = np.unravel_index(flat_idx, crop.shape)
        r = np.ceil(np.max(radii)).astype(int)
        sl = tuple(slice(max(ci - r, 0), ci + r + 1) for ci in c)
        sub = crop[sl]
        g = np.ogrid[
            tuple(
                slice(s.start - ci, s.start - ci + n)
                for s, ci, n in zip(sl, c, sub.shape)
            )
        ]
        mask = sum((gi / ri) ** 2 for gi, ri in zip(g, radii)) <= 1
        if only is not None:
            mask &= np.isin(sub, only)
        sub[mask] = label

    @staticmethod
    def _lesion(
        lab: np.ndarray, c: np.ndarray, r: np.ndarray, rng: np.random.Generator
    ) -> None:
        lo = np.maximum(np.floor(c - r).astype(int), 0)
        hi = np.ceil(c + r).astype(int) + 1
        sub = lab[lo[0] : hi[0], lo[1] : hi[1], lo[2] : hi[2]]
        g = np.ogrid[tuple(slice(a, b) for a, b in zip(lo, lo + np.array(sub.shape)))]
        q = sum(((gi - ci) / ri) ** 2 for gi, ci, ri in zip(g, c, r))
        wobble = (
            sum(  # smooth random lobulation so the infarct is not a clean ellipsoid
                np.sin(
                    sum(f * gi for f, gi in zip(rng.normal(0, 0.25, 3), g))
                    + rng.uniform(0, 6.3)
                )
                for _ in range(4)
            )
        )
        mask = q + 0.12 * (wobble + 2) <= 1
        sub[mask & np.isin(sub, (GM, DEEP_GM))] = LESION_GM
        sub[mask & np.isin(sub, (WM, PERIVENT, WMH))] = LESION_WM

    def sample(
        self, vol: np.ndarray, pos: np.ndarray, plane: str
    ) -> tuple[np.ndarray, np.ndarray]:
        """Thick-slice sample at slice centre `pos` (LPS mm); also returns pixel positions."""
        row, col, normal = (np.array(v, float) for v in _PLANES[plane])
        r = (np.arange(ROWS) - (ROWS - 1) / 2) * PIXEL_MM
        c = (np.arange(COLS) - (COLS - 1) / 2) * PIXEL_MM
        pts = pos + c[None, :, None] * row + r[:, None, None] * col  # (ROWS, COLS, 3)
        acc = np.zeros((ROWS, COLS), np.float32)
        offsets = (-THICK_MM / 3, 0.0, THICK_MM / 3)
        for off in offsets:
            a = (pts + off * normal - self.shift) @ self.rot.T / self.scale
            acc += _trilinear(
                vol,
                self.center[0] + a[..., 2],
                self.center[1] + a[..., 1],
                self.center[2] + a[..., 0],
            )
        return acc / len(offsets), pts


def _slicePositions(plane: str, n: int) -> list[np.ndarray]:
    steps = (np.arange(n) - (n - 1) / 2) * SPACING_MM
    if plane == "AX":
        return [
            np.array([0.0, 0.0, AXIAL_CENTER_MM + s]) for s in steps
        ]  # inferior first
    if plane == "SAG":
        return [np.array([s, 0.0, PLANE_LIFT_MM]) for s in steps]  # right to left
    return [np.array([0.0, s, PLANE_LIFT_MM]) for s in steps]  # anterior to posterior


def _renderStack(
    anat: _Anatomy,
    lut: np.ndarray,
    plane: str,
    n: int,
    rng: np.random.Generator,
    seq: str,
) -> tuple[np.ndarray, list[np.ndarray], tuple[float, float]]:
    """Synthesize one stack -> (uint16 pixels, slice centres, (centre, width))."""
    adc = seq == "adc"
    vol = lut.astype(np.float32)[anat.labels]
    positions = _slicePositions(plane, n)
    a, b, cz = rng.uniform(-0.08, 0.08, 3)
    d = rng.uniform(0.0, 0.15)
    imgs = []
    for pos in positions:
        img, pts = anat.sample(vol, pos, plane)
        x, y, z = (pts[..., i] / 100 for i in range(3))
        bias = 1 + a * x + b * y + cz * z + d * (x * x + y * y)  # smooth coil profile
        imgs.append(_blur(img, 0.6, (0, 1)) * (bias if not adc else 1))
    stack = np.stack(imgs)
    q = slice(ROWS // 4, 3 * ROWS // 4)
    if adc:
        ref = 1.0
        head = stack > 50
        stack = np.where(head, stack + rng.normal(0, 25, stack.shape), 0)
    else:
        ref = float(np.percentile(stack[:, q, q], 99.5)) / 1000.0 or 1.0
        stack = stack / ref
        sigma = rng.uniform(35, 50) if seq == "dwi" else rng.uniform(15, 30)
        stack = np.sqrt(
            (stack + rng.normal(0, sigma, stack.shape)) ** 2
            + rng.normal(0, sigma, stack.shape) ** 2
        )
    stack = _blur(stack, 0.4, (1, 2))
    pixels = np.clip(np.rint(stack), 0, MAX_STORED).astype(np.uint16)
    lo, hi = np.percentile(pixels[:, q, q], (1, 99.5))
    lo = 0.0 if adc else float(lo) * 0.8
    return pixels, positions, ((lo + float(hi)) / 2, max(float(hi) - lo, 1.0))


def _dateStr(value: str | dt.date) -> str:
    return value.strftime("%Y%m%d") if isinstance(value, dt.date) else str(value)


def _dataset(
    pixels: np.ndarray,
    pos: np.ndarray,
    plane: str,
    window: tuple[float, float],
    fields: dict,
) -> FileDataset:
    row, col, normal = _PLANES[plane]
    corner = (
        pos
        + (-(COLS - 1) / 2 * PIXEL_MM) * np.array(row)
        + (-(ROWS - 1) / 2 * PIXEL_MM) * np.array(col)
    )
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = PYDICOM_IMPLEMENTATION_UID
    ds = FileDataset("", Dataset(), file_meta=meta, preamble=b"\0" * 128)
    for key, value in fields.items():
        setattr(ds, key, value)
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.ImagePositionPatient = [round(float(v), 3) for v in corner]
    ds.ImageOrientationPatient = [float(v) for v in (*row, *col)]
    ds.SliceLocation = round(float(np.dot(pos, normal)), 3)
    ds.SliceThickness = THICK_MM
    ds.SpacingBetweenSlices = SPACING_MM
    ds.PixelSpacing = [PIXEL_MM, PIXEL_MM]
    ds.Rows, ds.Columns = pixels.shape
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.WindowCenter, ds.WindowWidth = round(window[0]), round(window[1])
    ds.RescaleIntercept, ds.RescaleSlope = 0, 1
    ds.BurnedInAnnotation = "NO"
    ds.PixelData = pixels.astype("<u2").tobytes()
    return ds


def buildStudy(
    model: BrainModel,
    *,
    patient_id: str,
    patient_name: str,
    patient_birth_date: str | dt.date,
    patient_sex: str,
    accession_number: str,
    study_date: str | dt.date,
    study_uid: str | None = None,
    seed: int = 0,
    slices: int = 12,
    lesion: str = "auto",
    slots: list[str] | tuple[str, ...] | None = None,
) -> dict[str, list[FileDataset]]:
    """Build the 6 VaiPacs series of one synthetic brain MR study.

    Returns {slot: [datasets in InstanceNumber order]} for the requested `slots`
    (default all of SLOTS). The same seed gives the same pixels and geometry;
    UIDs are new on every call unless `study_uid` is given (SOP/Series UIDs always new).
    Patient fields must be synthetic. `lesion`: "auto" (80% present, random side),
    "none", "left" or "right" (patient side).
    """
    wanted = tuple(slots) if slots is not None else SLOTS
    bad = [s for s in wanted if s not in SLOTS]
    if bad or lesion not in LESION_CHOICES or not 1 <= slices <= 64:
        raise ValueError(
            f"bad arguments: slots={bad} lesion={lesion!r} slices={slices}"
        )

    rng = np.random.default_rng(seed)
    anat = _Anatomy(model, rng, lesion)
    p = _tissueTable(anat.t2_gain)
    study_time = (
        f"{rng.integers(7, 19):02d}{rng.integers(0, 60):02d}{rng.integers(0, 60):02d}"
    )
    study = dict(
        PatientName=patient_name,
        PatientID=patient_id,
        PatientBirthDate=_dateStr(patient_birth_date),
        PatientSex=patient_sex,
        AccessionNumber=accession_number,
        StudyDate=_dateStr(study_date),
        SeriesDate=_dateStr(study_date),
        ContentDate=_dateStr(study_date),
        StudyTime=study_time,
        StudyInstanceUID=study_uid or generate_uid(),
        FrameOfReferenceUID=generate_uid(),
        StudyID="1",
        StudyDescription="MRI BRAIN",
        ReferringPhysicianName="",
        Modality="MR",
        Manufacturer="VaiPacs Synthetic",
        MagneticFieldStrength=1.5,
        BodyPartExamined="BRAIN",
        MRAcquisitionType="2D",
        ImageType=["ORIGINAL", "PRIMARY", "M", "NONE"],
        ImageComments="Synthetic image from BrainWeb simulated anatomy; not a real patient",
    )
    # slot -> [(description, sequence, lut, plane)]
    plan = {
        "stroke": [
            ("AX DWI", "dwi", _lutDwi(p, anat.dwi_gain), "AX"),
            ("AX ADC", "adc", _lutAdc(p, anat.adc_factor), "AX"),
        ],
        "contrast": [
            (f"{pl} T1 POST", "t1post", _lutT1Post(p), pl)
            for pl in ("AX", "SAG", "COR")
        ],
        "hemorrhage": [("AX SWAN", "swan", _lutSwan(p), "AX")],
        "comparison": [("AX T1", "t1", _lutT1(p), "AX")],
        "edema": [("AX T2 FLAIR", "flair", _lutFlair(p), "AX")],
        "vessels": [("AX T2", "t2", _lutT2(p), "AX")],
    }
    out: dict[str, list[FileDataset]] = {}
    series_number = 0
    for slot_index, slot in enumerate(SLOTS):
        series_number += len(plan[slot])
        if slot not in wanted:
            continue
        datasets: list[FileDataset] = []
        for group, (desc, seq, lut, plane) in enumerate(plan[slot]):
            srng = np.random.default_rng([seed, slot_index, group])
            pixels, positions, window = _renderStack(
                anat, lut, plane, slices, srng, seq
            )
            series = dict(
                study,
                **_SEQ[seq],
                SeriesDescription=desc,
                SeriesInstanceUID=generate_uid(),
                SeriesNumber=series_number - len(plan[slot]) + group + 1,
            )
            for img, pos in zip(pixels, positions):
                ds = _dataset(img, pos, plane, window, series)
                ds.InstanceNumber = len(datasets) + 1
                datasets.append(ds)
        out[slot] = datasets
    return out
