"""Per-image patient geometry (Phase 9, 3D cursor and reference lines): read at
processing, served in the viewer manifest, filled for older images by
backfill_instance_geometry. Synthetic DICOM only."""

import io
import logging
import uuid

import pydicom.config
import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from pydicom.dataelem import DataElement, RawDataElement
from pydicom.tag import Tag

from app_imaging.synthetic import datasetToBytes, phantom
from app_imaging.test_utils import (
    NAME_MARKER,
    getSeries,
    makeDataset,
    makeDicomBytes,
    makeInstance,
    makeStudy,
)
from app_imaging.utils import storeUploadedInstance
from app_ris.test_utils import makeStaff
from services.imaging_services import processInstanceNow, readInstanceGeometry
from utils_common.test_utils import assertError, assertPaginated

POSITION = [-114.75, -114.75, 12.5]
ORIENTATION = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
FRAME_UID = "1.2.826.0.1.3680043.8.498.1"
GEOMETRY = {
    "ImagePositionPatient": POSITION,
    "ImageOrientationPatient": ORIENTATION,
    "FrameOfReferenceUID": FRAME_UID,
}
NULLS = {
    "image_position_patient": None,
    "image_orientation_patient": None,
    "frame_of_reference_uid": None,
}
DEFAULT_MRN = "MRN000001"  # makeDataset's PatientID


def listUrl(series_id):
    return reverse("app_imaging:v1:admin-series-instances", kwargs={"pk": series_id})


def geometryOf(instance) -> dict:
    instance.refresh_from_db()
    return {key: getattr(instance, key) for key in NULLS}


def withRaw(ds, keyword, vr, value):
    """Plant a header value without pydicom's checks (bad values on purpose)."""
    ds[keyword] = DataElement(keyword, vr, value, validation_mode=pydicom.config.IGNORE)
    return ds


def withFileValue(ds, keyword, vr, values):
    """Plant a value as read from a file: raw bytes, converted only on access (as
    for an upload), so even a non-number DS like "abc" can be planted."""
    raw = "\\".join(values).encode()
    raw += b" " * (len(raw) % 2)  # DICOM values have even length
    tag = Tag(keyword)
    ds[tag] = RawDataElement(tag, vr, len(raw), raw, 0, False, True)
    return ds


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def series(study):
    return getSeries(study)


@pytest.fixture
def run(series, tech):
    """run(bytes, target=None) -> (final status, refreshed instance)."""

    def runOne(content, target=None):
        instance, _, error = storeUploadedInstance(
            target or series, SimpleUploadedFile("ignored.dcm", content), tech[0]
        )
        assert error is None
        final = processInstanceNow(instance.pk)
        instance.refresh_from_db()
        return final, instance

    return runOne


@pytest.mark.django_db
class TestReadAtProcessing:
    def test_import_stores_position_orientation_and_frame_uid(
        self, run, patient, caplog
    ):
        with caplog.at_level(logging.DEBUG):
            final, instance = run(makeDicomBytes(patient_id=patient.mrn, **GEOMETRY))

        assert final == "ready"
        assert geometryOf(instance) == {
            "image_position_patient": POSITION,
            "image_orientation_patient": ORIENTATION,
            "frame_of_reference_uid": FRAME_UID,
        }
        assert FRAME_UID not in caplog.text and NAME_MARKER not in caplog.text
        assert patient.mrn not in caplog.text

    def test_missing_tags_give_nulls_and_the_image_is_still_ready(self, run, patient):
        final, instance = run(makeDicomBytes(patient_id=patient.mrn))

        assert final == "ready" and instance.status == "ready"
        assert geometryOf(instance) == NULLS

    def test_bad_orientation_nulls_both_and_keeps_the_frame_uid(self, run, patient):
        ds = makeDataset(
            patient_id=patient.mrn, **{**GEOMETRY, "ImageOrientationPatient": None}
        )
        withRaw(ds, "ImageOrientationPatient", "DS", ["1", "0", "0", "0", "1"])

        final, instance = run(datasetToBytes(ds))

        assert final == "ready"
        assert geometryOf(instance) == {**NULLS, "frame_of_reference_uid": FRAME_UID}

    def test_two_series_of_one_study_share_a_frame_uid_two_studies_do_not(
        self, run, tech, patient, study
    ):
        def phantomBytes(fields, number):
            series_tags = phantom.makeSeries(number, f"SYNTHETIC {number}")
            return datasetToBytes(phantom.makeDataset(fields, series_tags, 0))

        def studyTags(accession):
            return phantom.studyFields(
                patient.mrn, f"{NAME_MARKER}^A", "O", accession, "20260101", "MRI"
            )

        first, second = studyTags("SYN-1"), studyTags("SYN-2")
        _, a1 = run(phantomBytes(first, 1))
        _, a2 = run(phantomBytes(first, 2), target=getSeries(study, "edema"))
        other = makeStudy(patient, tech[0])
        _, b1 = run(phantomBytes(second, 1), target=getSeries(other))

        assert a1.frame_of_reference_uid == a2.frame_of_reference_uid
        assert a1.frame_of_reference_uid == first["FrameOfReferenceUID"]
        assert b1.frame_of_reference_uid == second["FrameOfReferenceUID"]
        assert b1.frame_of_reference_uid != a1.frame_of_reference_uid
        for instance in (a1, a2, b1):
            assert instance.image_orientation_patient == ORIENTATION
            assert len(instance.image_position_patient) == 3


class TestReadInstanceGeometry:
    def test_orientation_is_rounded_to_6_places(self):
        ds = withRaw(
            makeDataset(**GEOMETRY),
            "ImageOrientationPatient",
            "DS",
            ["0.99999999", "0.00000001", "0", "0", "1", "0"],
        )

        assert readInstanceGeometry(ds)["image_orientation_patient"] == ORIENTATION

    @pytest.mark.parametrize(
        "keyword, value",
        [
            ("ImageOrientationPatient", ["1", "0", "0", "0", "1"]),  # 5 values
            ("ImageOrientationPatient", ["nan", "0", "0", "0", "1", "0"]),
            ("ImageOrientationPatient", ["inf", "0", "0", "0", "1", "0"]),
            ("ImageOrientationPatient", ["2", "0", "0", "0", "1", "0"]),  # not unit
            ("ImageOrientationPatient", ["0", "0", "0", "0", "1", "0"]),  # zero row
            # unit vectors 45 degrees apart: not orthogonal
            ("ImageOrientationPatient", ["1", "0", "0", "0.7071068", "0.7071068", "0"]),
            ("ImageOrientationPatient", ["abc", "0", "0", "0", "1", "0"]),
            ("ImagePositionPatient", ["1", "2"]),
            ("ImagePositionPatient", ["1", "2", "3", "4"]),
            ("ImagePositionPatient", ["1", "nan", "3"]),
            ("ImagePositionPatient", ["1", "-inf", "3"]),
            ("ImagePositionPatient", ["1", "x", "3"]),
        ],
    )
    def test_an_invalid_position_or_orientation_nulls_both(self, keyword, value):
        ds = withFileValue(makeDataset(**GEOMETRY), keyword, "DS", value)

        assert readInstanceGeometry(ds) == {
            **NULLS,
            "frame_of_reference_uid": FRAME_UID,
        }

    def test_one_missing_of_position_or_orientation_nulls_both(self):
        for missing in ("ImagePositionPatient", "ImageOrientationPatient"):
            ds = makeDataset(**{**GEOMETRY, missing: None})

            assert readInstanceGeometry(ds) == {
                **NULLS,
                "frame_of_reference_uid": FRAME_UID,
            }

    @pytest.mark.parametrize(
        "value",
        ["1.2.abc", "", " ", ".1.2", "1..2", "1.2.", "1.2.3; DROP", "9" * 65],
    )
    def test_an_invalid_frame_uid_is_null(self, value):
        ds = withRaw(makeDataset(**GEOMETRY), "FrameOfReferenceUID", "UI", value)

        geometry = readInstanceGeometry(ds)

        assert geometry["frame_of_reference_uid"] is None
        assert geometry["image_position_patient"] == POSITION  # the rest stays

    def test_a_64_character_frame_uid_is_kept(self):
        value = "1." + "2" * 62
        ds = withRaw(makeDataset(**GEOMETRY), "FrameOfReferenceUID", "UI", value)

        assert readInstanceGeometry(ds)["frame_of_reference_uid"] == value


@pytest.mark.django_db
class TestViewerManifest:
    def test_manifest_carries_the_geometry_or_nulls(self, tech, series):
        user, client = tech
        makeInstance(
            series,
            user,
            sort_key=1,
            image_position_patient=POSITION,
            image_orientation_patient=ORIENTATION,
            frame_of_reference_uid=FRAME_UID,
        )
        makeInstance(series, user, sort_key=2)

        rows = assertPaginated(client.get(listUrl(series.pk), {"fields": "viewer"}))

        assert rows[0]["image_position_patient"] == POSITION
        assert rows[0]["image_orientation_patient"] == ORIENTATION
        assert rows[0]["frame_of_reference_uid"] == FRAME_UID
        assert {key: rows[1][key] for key in NULLS} == NULLS

    def test_unknown_series_is_still_404(self, tech):
        assertError(
            tech[1].get(listUrl(uuid.uuid4()), {"fields": "viewer"}), 404, "not_found"
        )

    @pytest.mark.parametrize(
        "role, expected", [("Radiologist", 200), ("Admin", 403), (None, 403)]
    )
    def test_permissions_are_unchanged(self, series, role, expected):
        _, client = makeStaff(role)

        response = client.get(listUrl(series.pk), {"fields": "viewer"})

        assert response.status_code == expected

    def test_anonymous_is_401(self, api_client, series):
        assert (
            api_client.get(listUrl(series.pk), {"fields": "viewer"}).status_code == 401
        )


def storeHeader(instance, content=None, **tags):
    """Replace the instance's stored file (8x8 synthetic DICOM with `tags`)."""
    default_storage.delete(instance.dicom_key)
    saved = default_storage.save(
        instance.dicom_key,
        ContentFile(content or makeDicomBytes(rows=8, cols=8, **tags)),
    )
    assert saved == instance.dicom_key
    return instance


def backfill(*args) -> str:
    out = io.StringIO()
    call_command("backfill_instance_geometry", *args, stdout=out)
    return out.getvalue()


@pytest.mark.django_db
class TestBackfill:
    def test_fills_ready_images_only_and_runs_without_debug(
        self, settings, tech, series
    ):
        settings.DEBUG = False
        user = tech[0]
        target = storeHeader(makeInstance(series, user), **GEOMETRY)
        bare = makeInstance(series, user)  # its file has no geometry tags
        skipped = [
            storeHeader(
                makeInstance(series, user, deleted_at=timezone.now()), **GEOMETRY
            ),
            storeHeader(
                makeInstance(
                    series, user, status="rejected", reject_reason="invalid_dicom"
                ),
                **GEOMETRY,
            ),
            storeHeader(makeInstance(series, user, status="processing"), **GEOMETRY),
        ]
        filled = storeHeader(
            makeInstance(series, user, frame_of_reference_uid="1.2.3"), **GEOMETRY
        )

        out = backfill()

        assert "updated 1 / no_geometry 1 / failed 0" in out
        assert geometryOf(target) == {
            "image_position_patient": POSITION,
            "image_orientation_patient": ORIENTATION,
            "frame_of_reference_uid": FRAME_UID,
        }
        assert geometryOf(bare) == NULLS
        assert all(geometryOf(instance) == NULLS for instance in skipped)
        assert geometryOf(filled) == {**NULLS, "frame_of_reference_uid": "1.2.3"}

    def test_dry_run_writes_nothing(self, tech, series):
        target = storeHeader(makeInstance(series, tech[0]), **GEOMETRY)

        out = backfill("--dry-run")

        assert "updated 1 / no_geometry 0 / failed 0" in out and "dry run" in out
        assert geometryOf(target) == NULLS

    def test_missing_and_corrupt_files_are_counted_and_logged_without_phi(
        self, tech, series, caplog
    ):
        user = tech[0]
        missing = makeInstance(series, user)
        default_storage.delete(missing.dicom_key)
        corrupt = storeHeader(makeInstance(series, user), content=b"not a dicom file")
        good = storeHeader(makeInstance(series, user), **GEOMETRY)

        with caplog.at_level(logging.DEBUG):
            out = backfill()

        assert "updated 1 / no_geometry 0 / failed 2" in out
        assert geometryOf(good)["frame_of_reference_uid"] == FRAME_UID
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert sorted(warnings) == sorted(
            f"backfill_instance_geometry failed: instance={instance.pk}"
            for instance in (missing, corrupt)
        )
        for text in (caplog.text, out):
            assert NAME_MARKER not in text and DEFAULT_MRN not in text
            assert FRAME_UID not in text and ".dcm" not in text

    def test_second_run_updates_nothing(self, tech, series):
        target = storeHeader(makeInstance(series, tech[0]), **GEOMETRY)
        backfill()

        out = backfill()

        assert "updated 0 / no_geometry 0 / failed 0" in out
        assert geometryOf(target)["frame_of_reference_uid"] == FRAME_UID
