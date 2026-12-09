"""DICOM ingest upgrade (2026-12-04): duplicates stopped at import, multi-frame,
sort-key fallbacks, deterministic storage keys, viewer manifest fields, annotation
frames and accession/MRN linking. Synthetic data only."""

import re
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import default_storage
from django.urls import reverse
from django.utils import timezone
from pydicom.uid import generate_uid

from app_imaging import utils as imaging_utils
from app_imaging.models import Annotation, Instance, UnmatchedInstance, UnmatchedStudy
from app_imaging.test_utils import (
    importFile,
    makeDicomBytes,
    makeInstance,
    makeMultiframeBytes,
    makeSeries,
    makeStudy,
    storedFileNames,
)
from app_imaging.utils import DUPLICATE, storeUploadedInstance
from services.imaging_services import processInstanceNow
from utils_common.test_utils import (
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

ARROW = {"from": [1, 1], "to": [6, 6]}  # the makeInstance image is 8 x 8 px


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0], tagged=False)


@pytest.fixture
def ingest(tech, study, patient):
    """ingest(**dicom overrides) -> the processed Instance (imported, then run)."""

    def ingestOne(content=None, **overrides):
        overrides.setdefault("patient_id", patient.mrn)
        overrides.setdefault("AccessionNumber", study.order.accession_number)
        resp = importFile(tech[1], content or makeDicomBytes(**overrides))
        data = assertSuccess(resp, 202)
        assert data["result"] == "matched"
        processInstanceNow(data["instance_id"])
        instance = Instance.objects.get(pk=data["instance_id"])
        return instance

    return ingestOne


def dcmFiles():
    return [n for n in storedFileNames() if n.endswith(".dcm")]


@pytest.mark.django_db
class TestDuplicateAtImport:
    def test_same_sop_twice_is_200_duplicate_and_stores_nothing(
        self, tech, study, patient
    ):
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )
        first = assertSuccess(importFile(tech[1], content), 202)
        files_before = sorted(storedFileNames())

        resp = importFile(tech[1], content)

        data = assertSuccess(resp, 200)
        assert resp.json()["msg"] == "Already imported"
        assert data["result"] == "duplicate"
        assert data["instance_id"] == first["instance_id"]
        assert data["study_id"] == str(study.pk)
        assert data["accession"] == study.order.accession_number
        assert Instance.objects.filter(deleted_at__isnull=True).count() == 1
        assert sorted(storedFileNames()) == files_before and len(dcmFiles()) == 1

    def test_duplicate_in_another_series_is_still_a_duplicate(
        self, tech, study, patient
    ):
        sop = generate_uid()
        kwargs = {
            "patient_id": patient.mrn,
            "AccessionNumber": study.order.accession_number,
            "sop_uid": sop,
        }
        assertSuccess(importFile(tech[1], makeDicomBytes(**kwargs)), 202)

        resp = importFile(tech[1], makeDicomBytes(**kwargs))  # new SeriesInstanceUID

        assert assertSuccess(resp, 200)["result"] == "duplicate"
        assert Instance.objects.count() == 1 and study.series.count() == 1

    def test_same_sop_in_another_study_is_accepted(self, tech, patient, study):
        other = makeStudy(patient, tech[0], tagged=False)
        sop = generate_uid()
        for target in (study, other):
            content = makeDicomBytes(
                patient_id=patient.mrn,
                AccessionNumber=target.order.accession_number,
                sop_uid=sop,
            )
            assertSuccess(importFile(tech[1], content), 202)

        assert Instance.objects.filter(sop_instance_uid=sop).count() == 2

    def test_rejected_sop_resent_replaces_the_rejected_row(self, tech, study, patient):
        sop = generate_uid()
        base = {
            "patient_id": patient.mrn,
            "AccessionNumber": study.order.accession_number,
            "sop_uid": sop,
        }
        bad = assertSuccess(
            importFile(tech[1], makeDicomBytes(PixelData=None, **base)), 202
        )
        assert processInstanceNow(bad["instance_id"]) == "rejected"

        resp = importFile(tech[1], makeDicomBytes(**base))

        good = assertSuccess(resp, 202)
        assert good["instance_id"] != bad["instance_id"]
        old = Instance.objects.get(pk=bad["instance_id"])
        assert old.status == "rejected" and old.deleted_at is not None
        assert processInstanceNow(good["instance_id"]) == "ready"
        live = Instance.objects.filter(sop_instance_uid=sop, deleted_at__isnull=True)
        assert [i.pk for i in live] == [Instance.objects.get(pk=good["instance_id"]).pk]

    def test_deleted_instance_frees_its_sop(self, tech, study, patient):
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )
        first = assertSuccess(importFile(tech[1], content), 202)
        Instance.objects.filter(pk=first["instance_id"]).update(
            deleted_at=timezone.now()
        )

        assert assertSuccess(importFile(tech[1], content), 202)["result"] == "matched"

    def test_race_on_the_unique_index_returns_duplicate_and_keeps_one_file(
        self, tech, study, patient
    ):
        sop = generate_uid()
        content = makeDicomBytes(
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
            sop_uid=sop,
        )
        first = assertSuccess(importFile(tech[1], content), 202)
        series = study.series.get()
        real, calls = imaging_utils.getSopInstance, []

        def blindThenReal(target_study, sop_uid):
            calls.append(sop_uid)
            # the pre-check "misses" (a parallel import was not committed yet)
            return None if len(calls) == 1 else real(target_study, sop_uid)

        with mock.patch.object(imaging_utils, "getSopInstance", blindThenReal):
            instance, change, error = storeUploadedInstance(
                series, SimpleUploadedFile("x.dcm", content), tech[0], sop
            )

        assert error == DUPLICATE and change is None
        assert str(instance.pk) == first["instance_id"]
        assert len(dcmFiles()) == 1
        assert Instance.objects.count() == 1

    def test_second_storeUploadedInstance_with_same_sop_is_duplicate(
        self, tech, study, patient
    ):
        series = makeSeries(study)
        sop = generate_uid()
        content = makeDicomBytes(patient_id=patient.mrn)
        results = [
            storeUploadedInstance(
                series, SimpleUploadedFile("x.dcm", content), tech[0], sop
            )
            for _ in range(2)
        ]

        assert [r[2] for r in results] == [None, DUPLICATE]
        assert results[1][0].pk == results[0][0].pk
        assert len(dcmFiles()) == 1

    def test_duplicate_inside_a_mismatch_row(self, tech, patient):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="EXT-DUP")
        first = assertSuccess(importFile(tech[1], content), 202)
        files_before = sorted(storedFileNames())

        resp = importFile(tech[1], content)

        data = assertSuccess(resp, 200)
        assert data == {"result": "duplicate", "unmatched_id": first["unmatched_id"]}
        assert UnmatchedStudy.objects.count() == 1
        assert UnmatchedInstance.objects.count() == 1
        assert sorted(storedFileNames()) == files_before

    def test_other_sop_of_same_mismatch_study_is_added(self, tech, patient):
        study_uid = generate_uid()
        for number in (1, 2):
            content = makeDicomBytes(
                patient_id=patient.mrn,
                AccessionNumber="EXT-TWO",
                study_uid=study_uid,
                instance_number=number,
            )
            assertSuccess(importFile(tech[1], content), 202)

        assert UnmatchedInstance.objects.count() == 2


@pytest.mark.django_db
class TestAttachSkipsDuplicates:
    def test_sops_already_in_the_study_are_skipped_and_not_counted(
        self, tech, study, patient
    ):
        study_uid, sop_a, sop_b = generate_uid(), generate_uid(), generate_uid()
        in_study = makeDicomBytes(
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
            sop_uid=sop_a,
        )
        assertSuccess(importFile(tech[1], in_study), 202)
        for sop in (sop_a, sop_b):
            content = makeDicomBytes(
                patient_id=patient.mrn,
                AccessionNumber="EXT-ATT",
                study_uid=study_uid,
                sop_uid=sop,
            )
            assert assertSuccess(importFile(tech[1], content), 202)["result"] == (
                "unmatched"
            )
        row = UnmatchedStudy.objects.get()
        assert row.instances.count() == 2

        resp = tech[1].post(
            reverse("app_imaging:v1:admin-unmatched-attach", kwargs={"pk": row.pk}),
            {"order_id": str(study.order_id)},
            format="json",
        )

        assert assertSuccess(resp)["instance_count"] == 1
        live = Instance.objects.filter(study=study, deleted_at__isnull=True)
        assert sorted(live.values_list("sop_instance_uid", flat=True)) == sorted(
            [sop_a, sop_b]
        )
        assert not UnmatchedStudy.objects.exists()


@pytest.mark.django_db
class TestMultiframe:
    def test_cine_ready_with_frames_and_thumbnail(self, tech, study, patient):
        content = makeMultiframeBytes(
            frames=8,
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
        )
        data = assertSuccess(importFile(tech[1], content), 202)

        assert processInstanceNow(data["instance_id"]) == "ready"

        instance = Instance.objects.get(pk=data["instance_id"])
        assert instance.number_of_frames == 8
        assert default_storage.exists(instance.thumb_key)
        assert (instance.rows, instance.columns) == (16, 16)

    def test_single_frame_has_one_frame(self, ingest):
        assert ingest().number_of_frames == 1

    def test_encapsulated_multiframe_is_still_rejected(self, tech, study, patient):
        content = makeMultiframeBytes(
            frames=3,
            encapsulated=True,
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
        )
        data = assertSuccess(importFile(tech[1], content), 202)

        assert processInstanceNow(data["instance_id"]) == "rejected"

        instance = Instance.objects.get(pk=data["instance_id"])
        assert instance.reject_reason == "multiframe_not_supported"
        assert instance.thumb_key is None

    def test_colour_is_still_rejected(self, tech, study, patient):
        content = makeDicomBytes(
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
            SamplesPerPixel=3,
            PhotometricInterpretation="RGB",
            PlanarConfiguration=0,
        )
        data = assertSuccess(importFile(tech[1], content), 202)

        assert processInstanceNow(data["instance_id"]) == "rejected"
        assert (
            Instance.objects.get(pk=data["instance_id"]).reject_reason
            == "render_failed"
        )


def manifestUrl(series):
    return reverse("app_imaging:v1:admin-series-instances", kwargs={"pk": series.pk})


@pytest.mark.django_db
class TestSortKeyAndManifest:
    def test_slice_location_orders_instances_without_instance_number(self, ingest):
        series_uid = generate_uid()
        made = [
            ingest(SeriesInstanceUID=series_uid, InstanceNumber=None, SliceLocation=z)
            for z in (5.0, -3.0, 1.0)
        ]

        assert [i.sort_key for i in made] == [500, -300, 100]

    def test_image_position_z_is_the_next_fallback(self, ingest):
        series_uid = generate_uid()
        made = [
            ingest(
                SeriesInstanceUID=series_uid,
                InstanceNumber=None,
                ImagePositionPatient=[0.0, 0.0, z],
            )
            for z in (10.0, 2.0, 6.0)
        ]

        assert [i.sort_key for i in made] == [1000, 200, 600]

    def test_slice_location_beats_image_position(self, ingest):
        instance = ingest(
            InstanceNumber=None, SliceLocation=2.0, ImagePositionPatient=[0, 0, 9.0]
        )

        assert instance.sort_key == 200

    def test_instance_number_wins_when_present(self, ingest):
        instance = ingest(
            InstanceNumber=3, SliceLocation=-9.0, ImagePositionPatient=[0, 0, -5.0]
        )

        assert instance.sort_key == 3

    def test_upload_order_is_the_last_fallback(self, ingest):
        series_uid = generate_uid()
        made = [
            ingest(SeriesInstanceUID=series_uid, InstanceNumber=None) for _ in range(3)
        ]

        assert [i.sort_key for i in made] == [1, 2, 3]

    def test_manifest_is_ordered_by_sort_key_with_the_new_fields(self, tech, ingest):
        series_uid = generate_uid()
        made = [
            ingest(
                SeriesInstanceUID=series_uid,
                InstanceNumber=None,
                SliceLocation=z,
                WindowCenter=40,
                WindowWidth=400,
            )
            for z in (9.0, -1.0, 4.0)
        ]
        no_window = ingest(
            SeriesInstanceUID=series_uid, InstanceNumber=None, SliceLocation=20.0
        )

        rows = assertPaginated(
            tech[1].get(manifestUrl(made[0].series), {"fields": "viewer"})
        )

        assert [r["id"] for r in rows] == [
            str(made[1].pk), str(made[2].pk), str(made[0].pk), str(no_window.pk),
        ]  # fmt: skip
        assert [r["sort_key"] for r in rows] == [-100, 400, 900, 2000]
        assert all(r["frames"] == 1 for r in rows)
        assert rows[0]["window_center"] == 40.0 and rows[0]["window_width"] == 400.0
        assert rows[3]["window_center"] is None and rows[3]["window_width"] is None

    def test_manifest_reports_the_frame_count_of_a_cine(self, tech, study, patient):
        content = makeMultiframeBytes(
            frames=8,
            patient_id=patient.mrn,
            AccessionNumber=study.order.accession_number,
        )
        data = assertSuccess(importFile(tech[1], content), 202)
        processInstanceNow(data["instance_id"])
        series = study.series.get()

        rows = assertPaginated(tech[1].get(manifestUrl(series), {"fields": "viewer"}))

        assert [r["frames"] for r in rows] == [8]

    def test_slice_location_and_frames_are_stored(self, ingest):
        instance = ingest(InstanceNumber=None, SliceLocation=-2.5)

        assert instance.slice_location == -2.5 and instance.number_of_frames == 1


@pytest.mark.django_db
class TestDeterministicStorage:
    def test_keys_are_uuid_only_with_no_suffix(self, ingest):
        instance = ingest()

        base = f"studies/{instance.study_id}/{instance.series_id}/{instance.pk}"
        assert re.fullmatch(re.escape(base) + r"\.dcm", instance.dicom_key)
        assert instance.thumb_key == f"{base}.thumb.png"
        assert sorted(storedFileNames()) == sorted(
            [instance.dicom_key, instance.thumb_key]
        )

    def test_file_names_hold_no_uid_text(self, ingest):
        sop, series_uid = generate_uid(), generate_uid()

        ingest(sop_uid=sop, SeriesInstanceUID=series_uid)

        for name in storedFileNames():
            assert sop not in name and series_uid not in name

    def test_reprocessing_after_import_leaves_exactly_one_file_pair(self, ingest):
        instance = ingest()
        assert processInstanceNow(instance.pk) is None  # no-op rerun

        assert len(storedFileNames()) == 2


@pytest.mark.django_db
class TestLinking:
    def test_matching_accession_and_mrn_is_matched(self, tech, study, patient):
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(tech[1], content), 202)

        assert data["result"] == "matched" and data["study_id"] == str(study.pk)

    def test_wrong_mrn_is_patient_mismatch(self, tech, study):
        content = makeDicomBytes(
            patient_id="OTHER-MRN", AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(tech[1], content), 202)

        assert (data["result"], data["reason"]) == ("unmatched", "patient_mismatch")
        assert not Instance.objects.exists()

    def test_unknown_accession_is_no_order(self, tech, patient):
        content = makeDicomBytes(patient_id=patient.mrn, AccessionNumber="NOPE-123")

        data = assertSuccess(importFile(tech[1], content), 202)

        assert (data["result"], data["reason"]) == ("unmatched", "no_order")

    @pytest.mark.parametrize("closed", ["completed", "locked"])
    def test_closed_study_is_order_closed(self, tech, study, patient, closed):
        field = "completed_at" if closed == "completed" else "locked_at"
        setattr(study, field, timezone.now())
        study.save(update_fields=[field])
        content = makeDicomBytes(
            patient_id=patient.mrn, AccessionNumber=study.order.accession_number
        )

        data = assertSuccess(importFile(tech[1], content), 202)

        assert (data["result"], data["reason"]) == ("unmatched", "order_closed")


@pytest.fixture
def cine_instance(tech, study):
    return makeInstance(makeSeries(study), tech[0], number_of_frames=4)


def annotationUrl(instance):
    return reverse(
        "app_imaging:v1:admin-instance-annotations", kwargs={"pk": instance.pk}
    )


def annotationDetail(pk):
    return reverse("app_imaging:v1:admin-annotation-detail", kwargs={"pk": pk})


@pytest.mark.django_db
class TestAnnotationFrame:
    def draw(self, client, instance, **extra):
        return client.post(
            annotationUrl(instance), {"kind": "arrow", "geometry": ARROW, **extra},
            format="json",
        )  # fmt: skip

    def test_frame_defaults_to_zero(self, radiologist, cine_instance):
        data = assertSuccess(self.draw(radiologist[1], cine_instance), 201)

        assert data["frame"] == 0

    @pytest.mark.parametrize("frame", [0, 2, 3])
    def test_frame_below_frames_is_stored(self, radiologist, cine_instance, frame):
        data = assertSuccess(self.draw(radiologist[1], cine_instance, frame=frame), 201)

        assert data["frame"] == frame
        assert Annotation.objects.get(pk=data["id"]).frame == frame

    @pytest.mark.parametrize("frame", [4, 5, 10**6])
    def test_frame_at_or_above_frames_is_422(self, radiologist, cine_instance, frame):
        resp = self.draw(radiologist[1], cine_instance, frame=frame)

        errors = assertValidationError(resp, "frame")
        assert errors["frame"] == ["This image has no such frame."]
        assert not Annotation.objects.exists()

    @pytest.mark.parametrize("frame", [-1, "x", 1.5, None])
    def test_malformed_frame_is_422(self, radiologist, cine_instance, frame):
        assertValidationError(
            self.draw(radiologist[1], cine_instance, frame=frame), "frame"
        )

    def test_single_frame_image_accepts_only_frame_zero(self, tech, radiologist, study):
        single = makeInstance(makeSeries(study), tech[0])

        assertSuccess(self.draw(radiologist[1], single, frame=0), 201)
        assertValidationError(self.draw(radiologist[1], single, frame=1), "frame")

    def test_patch_moves_to_another_frame_and_bumps_version(
        self, radiologist, cine_instance
    ):
        created = assertSuccess(self.draw(radiologist[1], cine_instance), 201)

        resp = radiologist[1].patch(
            annotationDetail(created["id"]),
            {"version": 1, "frame": 3},
            format="json",
        )

        data = assertSuccess(resp)
        assert data["frame"] == 3 and data["version"] == 2

    def test_patch_to_a_missing_frame_is_422_and_changes_nothing(
        self, radiologist, cine_instance
    ):
        created = assertSuccess(self.draw(radiologist[1], cine_instance, frame=1), 201)

        resp = radiologist[1].patch(
            annotationDetail(created["id"]), {"version": 1, "frame": 4}, format="json"
        )

        assertValidationError(resp, "frame")
        row = Annotation.objects.get(pk=created["id"])
        assert (row.frame, row.version) == (1, 1)

    def test_list_returns_each_frame(self, radiologist, cine_instance):
        for frame in (2, 0):
            self.draw(radiologist[1], cine_instance, frame=frame)

        rows = assertPaginated(radiologist[1].get(annotationUrl(cine_instance)))

        assert sorted(r["frame"] for r in rows) == [0, 2]
