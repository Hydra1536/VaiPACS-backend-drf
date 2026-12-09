"""Brain model loading: the bundled BrainWeb copy, cache priority, fallbacks, and
build determinism. Synthetic data only; no network (the download is trapped)."""

import hashlib

import numpy as np
import pytest

from app_imaging.synthetic import buildStudy, loadBrainModel
from app_imaging.synthetic import model as model_module

BUNDLED_SHA256 = "74ce85aa75c8f49120d30263cff6ef6586f0b02d9ad81db9f8aab70b7e300ae1"
BUNDLED_BINCOUNT = [
    3241610,
    383106,
    970750,
    623270,
    116879,
    204692,
    927118,
    292206,
    31251,
    43517,
    45057,
    229681,
]


@pytest.fixture
def no_download(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("download must not be called")

    monkeypatch.setattr(model_module, "_download", fail)


def loadBundledLabels():
    with np.load(model_module.BUNDLED_NPZ, allow_pickle=False) as archive:
        return archive["labels"]


def writeBadNpz(path, kind):
    if kind == "not_zip":
        path.write_bytes(b"this is not a zip file")
        return
    labels = np.zeros(model_module.SHAPE, np.uint8)
    if kind == "wrong_shape":
        labels = labels[:10]
    elif kind == "wrong_dtype":
        labels = labels.astype(np.int16)
    elif kind == "label_too_big":
        labels = loadBundledLabels().copy()
        labels[0, 0, 0] = model_module.N_TISSUES
    np.savez(path, labels=labels)


def test_empty_cache_without_download_uses_the_bundled_model(tmp_path, no_download):
    result = loadBrainModel(tmp_path, allow_download=False)

    assert result.source == "brainweb"
    assert "bundled" in result.message
    assert result.labels.shape == model_module.SHAPE
    assert result.labels.dtype == np.uint8


def test_a_valid_cache_file_wins_over_the_bundle(tmp_path, no_download):
    np.save(tmp_path / model_module.NPY_NAME, loadBundledLabels())

    result = loadBrainModel(tmp_path, allow_download=False)

    assert result.source == "brainweb"
    assert str(tmp_path) in result.message
    assert "bundled" not in result.message


def test_missing_bundle_without_download_falls_back_to_the_phantom(
    tmp_path, monkeypatch, no_download
):
    monkeypatch.setattr(model_module, "BUNDLED_NPZ", tmp_path / "missing.npz")

    result = loadBrainModel(tmp_path, allow_download=False)

    assert result.source == "phantom"
    assert result.labels.shape == model_module.SHAPE


@pytest.mark.parametrize(
    "kind",
    ["not_zip", "wrong_shape", "wrong_dtype", "label_too_big"],
    ids=["not-zip", "shape", "dtype", "label-12"],
)
def test_a_corrupt_bundle_falls_back_to_the_phantom_without_error(
    tmp_path, monkeypatch, no_download, kind
):
    bad = tmp_path / "bad.npz"
    writeBadNpz(bad, kind)
    monkeypatch.setattr(model_module, "BUNDLED_NPZ", bad)

    result = loadBrainModel(tmp_path / "cache", allow_download=False)

    assert result.source == "phantom"
    assert result.labels.shape == model_module.SHAPE


def test_the_bundled_labels_are_the_expected_model():
    labels = loadBundledLabels()

    assert labels.shape == model_module.SHAPE and labels.dtype == np.uint8
    assert hashlib.sha256(labels.tobytes()).hexdigest() == BUNDLED_SHA256
    counts = np.bincount(labels.ravel(), minlength=model_module.N_TISSUES)
    assert counts.tolist() == BUNDLED_BINCOUNT


def test_the_bundle_path_is_relative_to_the_module():
    path = model_module.BUNDLED_NPZ

    assert path.exists()
    assert path.parent.name == "data"
    assert path.parent.parent == path.parent.parent.resolve()
    assert path.parent.parent.name == "synthetic"


def buildSmallStudy(model, seed):
    return buildStudy(
        model,
        patient_id="SYN-DET-1",
        patient_name="TEST^DETERMINISM",
        patient_birth_date="19700101",
        patient_sex="O",
        accession_number="SYN-ACC-DET",
        study_date="20260101",
        seed=seed,
        slices=1,
        lesion="left",
        slots=["stroke"],
    )


def describeStudy(study):
    return {
        slot: [(ds.SeriesDescription, ds.SeriesNumber) for ds in datasets]
        for slot, datasets in study.items()
    }


def test_build_study_is_deterministic_per_seed(tmp_path, no_download):
    model = loadBrainModel(tmp_path, allow_download=False)

    first = buildSmallStudy(model, seed=7)
    second = buildSmallStudy(model, seed=7)
    other = buildSmallStudy(model, seed=8)

    assert describeStudy(first) == describeStudy(second)
    for slot, datasets in first.items():
        for a, b in zip(datasets, second[slot], strict=True):
            assert np.array_equal(a.pixel_array, b.pixel_array)
    differs = any(
        not np.array_equal(a.pixel_array, b.pixel_array)
        for slot, datasets in first.items()
        for a, b in zip(datasets, other[slot], strict=True)
    )
    assert differs
