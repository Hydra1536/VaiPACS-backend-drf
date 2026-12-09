"""Brain label model: the BrainWeb subject 04 crisp model, or a procedural phantom."""

from __future__ import annotations

import gzip
import logging
import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

# Labels of the BrainWeb 20-subject models (Aubert-Broche 2006). The phantom uses them too.
(BG, CSF, GM, WM, FAT, MUSCLE, SKIN, SKULL, VESSEL, FAT2, DURA, MARROW) = range(12)
N_TISSUES = 12

SHAPE = (181, 217, 181)  # (z, y, x), 1 mm voxels, RAS index order (x->R, y->A, z->S)
RAW_SHAPE = (362, 434, 362)  # BrainWeb native grid, 0.5 mm
BRAINWEB_URL = (
    "https://brainweb.bic.mni.mcgill.ca/cgi/brainweb1?do_download_alias=subject04_crisp"
    "&format_value=raw_byte&zip_value=gnuzip&who_registered=synthetic_demo"
    "&download_for_real=%5BStart+download%21%5D"
)
RAW_NAME = "subject04_crisp.rawb.gz"
NPY_NAME = "subject04_crisp_1mm.npy"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / ".cache" / "brainweb"
# the same 1 mm labels, shipped in git and the image so every env seeds identical images
BUNDLED_NPZ = Path(__file__).resolve().parent / "data" / "subject04_crisp_1mm.npz"


@dataclass(frozen=True)
class BrainModel:
    """Tissue labels (uint8, shape SHAPE, RAS index order) and where they came from."""

    labels: np.ndarray
    source: str  # "brainweb" | "phantom"
    message: str


def loadBrainModel(
    cache_dir: str | os.PathLike[str] | None = None, allow_download: bool = True
) -> BrainModel:
    """Load BrainWeb subject 04, else the phantom.

    Order: ``subject04_crisp_1mm.npy`` in the cache, the copy bundled with the app
    (``data/subject04_crisp_1mm.npz``), a download (only with ``allow_download``),
    then ``buildPhantom()``. The 0.5 mm download (~3.4 MB gzip, ~57 MB raw) is
    reduced once to a 1 mm 181x217x181 grid by majority vote and cached as the .npy.
    Any load, download or validation failure falls back to the phantom.
    """
    cache = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
    npy = cache / NPY_NAME
    try:
        if npy.exists():
            labels = np.load(npy, allow_pickle=False)
            _validate(labels, SHAPE)
            return BrainModel(labels, "brainweb", f"BrainWeb subject04 from {npy}")
        if BUNDLED_NPZ.exists():
            with np.load(BUNDLED_NPZ, allow_pickle=False) as archive:
                labels = archive["labels"]
            _validate(labels, SHAPE)
            return BrainModel(
                labels, "brainweb", "BrainWeb subject04 bundled with the app"
            )
        raw = cache / RAW_NAME
        if not raw.exists():
            if not allow_download:
                raise FileNotFoundError("BrainWeb model not cached and download off")
            _download(raw)
        data = np.frombuffer(gzip.open(raw, "rb").read(), np.uint8)
        if data.size != np.prod(RAW_SHAPE):
            raise ValueError(f"unexpected BrainWeb size {data.size}")
        labels = _downsample(data.reshape(RAW_SHAPE))
        _validate(labels, SHAPE)
        np.save(npy, labels)
        return BrainModel(labels, "brainweb", f"BrainWeb subject04 built from {raw}")
    except Exception as exc:  # any failure -> deterministic phantom
        logger.warning(
            "BrainWeb model unavailable, using phantom: %s", type(exc).__name__
        )
        return BrainModel(
            buildPhantom(), "phantom", f"procedural phantom ({type(exc).__name__})"
        )


def _download(dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(BRAINWEB_URL, headers={"User-Agent": "synthetic-mri"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
        fh.write(resp.read())
    with gzip.open(tmp, "rb") as gz:  # reject an HTML error page before caching
        gz.read(16)
    tmp.replace(dest)


def _downsample(raw: np.ndarray) -> np.ndarray:
    """0.5 mm -> 1 mm by majority vote over 2x2x2 blocks."""
    blocks = raw.reshape(181, 2, 217, 2, 181, 2)
    counts = np.stack(
        [
            (blocks == lab).sum(axis=(1, 3, 5), dtype=np.uint8)
            for lab in range(N_TISSUES)
        ]
    )
    counts[VESSEL] *= 2  # keep thin vessels and sinuses after downsampling
    return counts.argmax(axis=0).astype(np.uint8)


def _validate(labels: np.ndarray, shape: tuple[int, int, int]) -> None:
    if labels.shape != shape or labels.dtype != np.uint8 or labels.max() >= N_TISSUES:
        raise ValueError("bad label volume")
    hist = np.bincount(labels.ravel(), minlength=N_TISSUES) / labels.size
    if min(hist[CSF], hist[GM], hist[WM]) < 0.01:
        raise ValueError("label histogram lacks CSF/GM/WM")


def buildPhantom() -> np.ndarray:
    """Deterministic procedural head with the BrainWeb label scheme and grid."""
    nz, ny, nx = SHAPE
    z, y, x = np.ogrid[:nz, :ny, :nx]
    z = (z - 90.0).astype(np.float32)
    y = (y - 108.0).astype(np.float32)
    x = (x - 90.0).astype(np.float32)
    rng = np.random.default_rng(4)

    def waves(n: int, fmin: float, fmax: float) -> np.ndarray:
        out = np.zeros(SHAPE, np.float32)
        for _ in range(n):
            f = rng.normal(size=3)
            f *= rng.uniform(fmin, fmax) / np.linalg.norm(f)
            out += np.sin(f[0] * x + f[1] * y + f[2] * z + rng.uniform(0, 6.3))
        return out / np.sqrt(n / 2)

    # approximate depth (mm) below the scalp of an ellipsoidal head
    r = np.sqrt((x / 74) ** 2 + (y / 96) ** 2 + ((z + 4) / 84) ** 2)
    depth = (1 - r) * 82 + 1.5 * waves(4, 0.02, 0.05)
    folds = waves(16, 0.25, 0.4)

    lab = np.zeros(SHAPE, np.uint8)
    lab[depth > 0] = SKIN
    lab[depth > 2.5] = FAT
    lab[depth > 5] = SKULL
    lab[(depth > 7) & (depth < 9)] = MARROW
    lab[depth > 11] = DURA
    lab[depth > 12] = CSF
    lab[depth > 14.5] = GM
    sulci = (np.abs(folds) < 0.12) & (depth < 30)
    lab[(depth > 18) & ~((np.abs(folds) < 0.45) & (depth < 32))] = WM
    lab[sulci & (depth > 14.5)] = CSF
    lab[(np.abs(x) < 1.5) & (z > -10) & (depth > 12) & (depth < 50)] = CSF  # fissure
    lab[(np.abs(x) < 2) & (z > 0) & (depth > 11) & (depth < 13.5)] = VESSEL  # sinus

    def ell(
        cx: float, cy: float, cz: float, a: float, b: float, c: float
    ) -> np.ndarray:
        return ((x - cx) / a) ** 2 + ((y - cy) / b) ** 2 + ((z - cz) / c) ** 2 < 1

    for s in (-1, 1):
        lab[ell(s * 22, 4, 0, 6, 12, 8) | ell(s * 9, -14, 2, 7, 11, 7)] = (
            GM  # deep nuclei
        )
        lab[ell(s * 13, 16, 12, 4, 8, 6)] = GM  # caudate
        lab[ell(s * 8, 0, 14, 5, 30, 8) | ell(s * 10, -26, 6, 4, 10, 10)] = (
            CSF  # ventricles
        )
    lab[(np.abs(x) < 1.5) & (np.abs(y + 2) < 10) & (z > -6) & (z < 8)] = (
        CSF  # 3rd ventricle
    )
    return lab
