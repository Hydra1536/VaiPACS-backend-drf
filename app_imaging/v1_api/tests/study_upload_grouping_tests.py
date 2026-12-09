"""Files imported into an order's study (Import, matched by accession; the study
upload is gone since 2026-12-04): series grouping by SeriesInstanceUID, later
additions, header rewrite, rejects and abuse cases. Synthetic data only. The basic
import checks live in import_views_tests.py."""

import io

import pydicom
import pytest
from django.urls import reverse
from pydicom.uid import generate_uid

from app_audit.models import AuditLog
from app_imaging.models import Instance, Series
from app_imaging.test_utils import (
    NAME_MARKER,
    makeDicomBytes,
    makeFakeDicomBytes,
    importFile,
    makeStudy,
    readStored,
    storedFileNames,
    uploadFile,
)
from utils_common.test_utils import assertError, assertSuccess


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0], tagged=False)  # an empty study


@pytest.fixture
def send(tech, study, patient, django_capture_on_commit_callbacks):
    """send(**dicom overrides) -> response data; the processing task runs on commit."""

    def sendOne(patient_id=None, **overrides):
        with django_capture_on_commit_callbacks(execute=True):
            resp = uploadFile(
                tech[1],
                study.pk,
                makeDicomBytes(patient_id=patient_id or patient.mrn, **overrides),
            )
        return assertSuccess(resp, 202)

    return sendOne


def storedDataset(instance):
    instance.refresh_from_db()
    return pydicom.dcmread(io.BytesIO(readStored(instance.dicom_key)))


@pytest.mark.django_db
class TestGrouping:
    # BT2.230
    def test_two_series_are_grouped_by_series_instance_uid(self, study, send):
        uid_a, uid_b = generate_uid(), generate_uid()

        first = [
            send(SeriesInstanceUID=uid_a, SeriesDescription="AX DWI", InstanceNumber=n)
            for n in (1, 2, 3)
        ]
        second = [
            send(SeriesInstanceUID=uid_b, SeriesDescription="AX T2", InstanceNumber=n)
            for n in (1, 2)
        ]

        assert len({row["series_id"] for row in first}) == 1
        assert len({row["series_id"] for row in second}) == 1
        assert first[0]["series_id"] != second[0]["series_id"]
        assert study.series.count() == 2
        series_a = Series.objects.get(pk=first[0]["series_id"])
        assert series_a.series_instance_uid == uid_a
        assert series_a.description == "AX DWI" and series_a.modality == "MR"
        assert series_a.slot is None  # not an expected label: staff tag it
        assert series_a.instances.filter(status="ready").count() == 3
        assert Series.objects.get(pk=second[0]["series_id"]).instances.count() == 2

    # BT2.231
    def test_adding_a_series_later_keeps_the_first_one(self, study, send):
        uid_a = generate_uid()
        send(SeriesInstanceUID=uid_a)
        later = send(SeriesInstanceUID=generate_uid())

        assert study.series.count() == 2
        assert Series.objects.get(pk=later["series_id"]).display_order == 2

    # BT2.232
    def test_adding_slices_later_joins_the_existing_series(self, study, send):
        uid = generate_uid()
        first = send(SeriesInstanceUID=uid, InstanceNumber=1)
        send(SeriesInstanceUID=generate_uid())
        again = send(SeriesInstanceUID=uid, InstanceNumber=2)

        assert again["series_id"] == first["series_id"]
        assert study.series.count() == 2
        assert Series.objects.get(pk=first["series_id"]).instances.count() == 2

    # BT2.233
    def test_header_is_rewritten_in_the_stored_file(self, study, patient, send):
        foreign_study_uid = generate_uid()
        data = send(patient_id=patient.mrn.lower(), study_uid=foreign_study_uid)

        instance = Instance.objects.get(pk=data["instance_id"])
        ds = storedDataset(instance)
        assert ds.StudyInstanceUID == study.study_instance_uid
        assert ds.StudyInstanceUID != foreign_study_uid
        assert ds.PatientID == patient.mrn
        assert str(ds.PatientName) == f"{patient.last_name}^{patient.first_name}"
        assert ds.AccessionNumber == study.order.accession_number
        assert NAME_MARKER not in str(ds.PatientName)
        assert ds.SeriesInstanceUID == instance.series.series_instance_uid

    # BT2.234
    def test_only_the_rewritten_file_stays_in_storage(self, send):
        send()

        names = storedFileNames()
        assert len([n for n in names if n.endswith(".dcm")]) == 1
        assert not any(NAME_MARKER in n for n in names)

    # BT2.235
    def test_wrong_patient_id_goes_to_mismatch_not_the_study(self, study, send):
        data = send(patient_id="SOMEONE-ELSE")

        assert data["result"] == "unmatched"
        assert data["reason"] == "patient_mismatch"
        assert not Instance.objects.exists() and study.series.count() == 0

    # BT2.236
    def test_duplicate_sop_uid_is_stopped_at_import_even_in_another_series(
        self, tech, study, patient
    ):
        sop = generate_uid()
        sent = [
            uploadFile(
                tech[1],
                study.pk,
                makeDicomBytes(
                    patient_id=patient.mrn,
                    SOPInstanceUID=sop,
                    SeriesInstanceUID=generate_uid(),
                ),
            )
            for _ in range(2)
        ]

        first = assertSuccess(sent[0], 202)
        second = assertSuccess(sent[1], 200)  # updated 2026-12-04: no rejected row
        assert second["result"] == "duplicate"
        assert second["instance_id"] == first["instance_id"]
        assert Instance.objects.count() == 1

    # BT2.237
    def test_series_description_is_truncated_and_stored_as_inert_text(
        self, study, send
    ):
        payload = "<script>alert(1)</script>" + "x" * 100
        data = send(SeriesInstanceUID=generate_uid(), SeriesDescription=payload)

        series = Series.objects.get(pk=data["series_id"])
        assert len(series.description) <= 64
        assert series.description.startswith("<script>")  # text, never interpreted

    # BT2.238
    def test_missing_series_instance_uid_is_422_invalid_dicom(self, tech, study):
        resp = uploadFile(tech[1], study.pk, makeDicomBytes(SeriesInstanceUID=None))

        assertError(resp, 422, "invalid_dicom")
        assert Instance.objects.count() == 0 and study.series.count() == 0
        assert storedFileNames() == []

    # BT2.239
    @pytest.mark.parametrize("uid", [""], ids=["empty"])
    def test_unusable_series_uid_is_422(self, tech, study, uid):
        resp = uploadFile(tech[1], study.pk, makeDicomBytes(SeriesInstanceUID=uid))

        assertError(resp, 422, "invalid_dicom")
        assert study.series.count() == 0

    # BT2.240
    def test_unparseable_dicom_body_is_422_without_creating_a_series(self, tech, study):
        resp = uploadFile(tech[1], study.pk, makeFakeDicomBytes())

        assertError(resp, 422, "invalid_dicom")
        assert study.series.count() == 0

    # BT2.242
    def test_each_upload_is_audited_without_phi(self, tech, study, send):
        send(SeriesInstanceUID=generate_uid())
        send(SeriesInstanceUID=generate_uid())

        rows = AuditLog.objects.filter(action="instance.upload")
        assert rows.count() == 2
        for row in rows:
            blob = f"{row.target_repr} {row.changes} {row.user_agent}"
            assert NAME_MARKER not in blob and study.order.accession_number not in blob

    # BT2.243
    def test_other_study_is_untouched(self, tech, patient, study, send):
        other = makeStudy(patient, tech[0], tagged=False)

        send(SeriesInstanceUID=generate_uid())

        assert (
            other.series.count() == 0
            and Instance.objects.filter(study=other).count() == 0
        )


@pytest.mark.django_db
class TestUploadSecurity:
    # BT2.244
    def test_series_uid_of_another_study_never_merges_across_studies(
        self, tech, patient, study, django_capture_on_commit_callbacks
    ):
        other = makeStudy(patient, tech[0], tagged=False)
        shared_uid = generate_uid()
        for target in (study, other):
            with django_capture_on_commit_callbacks(execute=True):
                uploadFile(
                    tech[1],
                    target.pk,
                    makeDicomBytes(
                        patient_id=patient.mrn, SeriesInstanceUID=shared_uid
                    ),
                )

        assert study.series.count() == 1 and other.series.count() == 1
        assert study.series.first().pk != other.series.first().pk

    # BT2.245
    def test_content_type_confusion_cannot_pass_a_non_dicom_file(self, tech, study):
        from django.core.files.uploadedfile import SimpleUploadedFile

        url = reverse("app_imaging:v1:admin-import")
        for name, content, ctype in (
            (
                "scan.dcm",
                b"<html><script>alert(1)</script></html>",
                "application/dicom",
            ),
            ("scan.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 200, "image/png"),
            ("scan.dcm", b"%PDF-1.4 " + b"\0" * 200, "application/dicom"),
            ("scan.exe", b"MZ" + b"\0" * 200, "application/octet-stream"),
        ):
            resp = tech[1].post(
                url,
                {"file": SimpleUploadedFile(name, content, content_type=ctype)},
                format="multipart",
            )
            assert resp.status_code == 422, name

        assert Instance.objects.count() == 0 and storedFileNames() == []

    # BT2.246
    def test_dicom_bytes_with_a_wrong_extension_and_type_are_accepted(
        self, tech, study
    ):
        from django.core.files.uploadedfile import SimpleUploadedFile

        url = reverse("app_imaging:v1:admin-import")
        resp = tech[1].post(
            url,
            {
                "file": SimpleUploadedFile(
                    "scan.txt", makeDicomBytes(), content_type="text/plain"
                )
            },
            format="multipart",
        )

        assertSuccess(resp, 202)  # the content decides, never the name or type

    # BT2.247
    def test_oversized_upload_is_413_and_stores_nothing(self, tech, study, settings):
        settings.DICOM_MAX_FILE_MB = 1

        resp = importFile(tech[1], makeDicomBytes().ljust(1024 * 1024 + 1, b"\0"))

        assertError(resp, 413, "file_too_large")
        assert storedFileNames() == [] and Instance.objects.count() == 0

    # BT2.248
    @pytest.mark.parametrize(
        "name",
        ["../../etc/passwd", "..\\..\\x.dcm", "a\x00.dcm", "%2e%2e%2fx.dcm", "A" * 400],
    )
    def test_hostile_file_names_never_reach_storage_keys(self, tech, study, name):
        resp = uploadFile(tech[1], study.pk, makeDicomBytes(), name=name)

        assert resp.status_code in (202, 422)
        for stored in storedFileNames():
            assert ".." not in stored and "passwd" not in stored and "%2e" not in stored

    # BT2.249
    @pytest.mark.parametrize(
        "role, expected",
        # import: Front desk and Technologist; never the radiologist or Admin (2026-12-06)
        [("tech", 202), ("radiologist", 403), ("desk", 202), ("admin", 403)],
    )
    def test_permission_matrix(
        self, tech, radiologist, desk, admin_staff, study, role, expected
    ):
        client = {
            "tech": tech,
            "radiologist": radiologist,
            "desk": desk,
            "admin": admin_staff,
        }[role][1]

        assert uploadFile(client, study.pk, makeDicomBytes()).status_code == expected

    # BT2.250
    def test_anonymous_is_401(self, api_client, study):
        assert uploadFile(api_client, study.pk, makeDicomBytes()).status_code == 401
