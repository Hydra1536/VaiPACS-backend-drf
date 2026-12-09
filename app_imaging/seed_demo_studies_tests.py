"""seed_demo_studies writes the full stroke protocol (expected + optional series).
Tiny synthetic datasets only: no BrainWeb download."""

from pydicom.uid import generate_uid

from app_imaging.enums import PROCEDURE_EXTRA_SERIES, PROCEDURE_SERIES
from app_imaging.management.commands.seed_demo_studies import (
    STROKE,
    toFullProtocol,
)
from app_imaging.test_utils import makeDataset

# buildStudy's stacks per slot (SeriesDescription), in its order
BUILT = {
    "stroke": ["AX DWI", "AX ADC"],
    "contrast": ["AX T1 POST", "SAG T1 POST", "COR T1 POST"],
    "hemorrhage": ["AX SWAN"],
    "comparison": ["AX T1"],
    "edema": ["AX T2 FLAIR"],
    "vessels": ["AX T2"],
}


def makeBuilt(slices=2):
    built, number = {}, 0
    for slot, descriptions in BUILT.items():
        built[slot] = []
        for description in descriptions:
            number += 1
            series_uid = generate_uid()
            built[slot] += [
                makeDataset(
                    rows=4,
                    cols=4,
                    instance_number=n,
                    SeriesInstanceUID=series_uid,
                    SeriesDescription=description,
                    SeriesNumber=number,
                )
                for n in range(1, slices + 1)
            ]
    return built


def test_full_protocol_is_the_expected_series_plus_the_optional_ones():
    expected, extras = toFullProtocol(makeBuilt())

    labels = dict(PROCEDURE_SERIES[STROKE])
    assert list(expected) == list(labels)
    for slot, stack in expected.items():
        assert {ds.SeriesDescription for ds in stack} == {labels[slot]}
        assert len({ds.SeriesInstanceUID for ds in stack}) == 1 and len(stack) == 2
    extra_series = {}
    for ds in extras:
        extra_series.setdefault(ds.SeriesInstanceUID, []).append(ds)
    assert [s[0].SeriesDescription for s in extra_series.values()] == (
        PROCEDURE_EXTRA_SERIES[STROKE]
    )
    assert all([ds.InstanceNumber for ds in s] == [1, 2] for s in extra_series.values())
    everything = [ds for stack in expected.values() for ds in stack] + extras
    assert 10 <= len(expected) + len(extra_series) <= 15
    assert len({ds.SOPInstanceUID for ds in everything}) == len(everything)
    assert all(
        ds.SOPInstanceUID == ds.file_meta.MediaStorageSOPInstanceUID
        for ds in everything
    )
    series_numbers = {ds.SeriesNumber for ds in everything}
    assert len(series_numbers) == len(expected) + len(extra_series)


def test_every_procedure_has_10_to_15_series_and_no_label_clash():
    for procedure, series in PROCEDURE_SERIES.items():
        expected = [label.casefold() for _, label in series]
        extras = [label.casefold() for label in PROCEDURE_EXTRA_SERIES[procedure]]
        assert 10 <= len(expected) + len(extras) <= 15, procedure
        # an optional label equal to an expected one would be auto-tagged
        assert len(set(expected + extras)) == len(expected) + len(extras), procedure
