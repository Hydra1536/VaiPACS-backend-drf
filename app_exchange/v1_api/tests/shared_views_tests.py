"""The public share link: manifest + de-identified DICOM stream. Token enumeration,
expiry, de-identification, determinism, audit and path abuse. Synthetic data only."""

import hashlib
import io
import json
import logging
import uuid
from datetime import date, timedelta
from unittest import mock

import pydicom
import pytest
from django.core.files.storage import default_storage
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_exchange.deid import findDobLeaks
from app_exchange.models import Dispatch, ShareToken
from app_exchange.test_utils import (
    BIRTH,
    BIRTH_TEXT,
    PLANTED_MRN,
    getToken,
    instanceUrl,
    makeDispatchable,
    manifestUrl,
    plantAll,
    sendDispatch,
)
from app_imaging.models import Instance
from app_imaging.test_utils import NAME_MARKER
from app_ris.test_utils import makePatient, makeStaff

SAMPLE_MRN = "MRN-ZZ-5151"


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture(autouse=True)
def mocked_sender(monkeypatch):
    monkeypatch.setattr(
        "app_exchange.v1_api.views.dispatch_views.sendHl7Message", mock.MagicMock()
    )


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


@pytest.fixture
def patient(radiologist):
    return makePatient(
        radiologist[0], mrn=SAMPLE_MRN, birth_date=BIRTH.isoformat(), sex="F"
    )


def build(radiologist, patient):
    """(study, dispatch, token) with every stored file holding planted identifiers."""
    study = makeDispatchable(radiologist[0], patient)
    plantAll(study)
    assert sendDispatch(radiologist[1], study, key=str(uuid.uuid4())).status_code == 201
    dispatch = Dispatch.objects.get(study=study)
    return study, dispatch, getToken(dispatch)


@pytest.fixture
def shared(radiologist, patient):
    return build(radiologist, patient)


def fetch(api_client, token, n=1):
    resp = api_client.get(instanceUrl(token, n))
    assert resp.status_code == 200, resp.content
    return resp, pydicom.dcmread(io.BytesIO(resp.content))


def sha(key):
    with default_storage.open(key, "rb") as stored:
        return hashlib.sha256(stored.read()).hexdigest()


@pytest.mark.django_db
class TestManifest:
    # BT6.270
    def test_valid_token_returns_the_manifest(self, api_client, shared):
        study, dispatch, token = shared

        resp = api_client.get(manifestUrl(token))

        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"msg", "data"}
        data = body["data"]
        assert set(data) == {"accession", "expires_at", "image_count", "series"}
        assert data["image_count"] == 6 and len(data["series"]) == 6
        assert data["accession"].startswith("EXP-")
        numbers = [i["n"] for s in data["series"] for i in s["instances"]]
        assert numbers == [1, 2, 3, 4, 5, 6]
        for series in data["series"]:
            assert series["part"] == "current"
            for item in series["instances"]:
                assert item["url"].endswith(f"/shared/{token}/instances/{item['n']}")
                assert item["sop_instance_uid"].startswith("2.25.")
            assert series["series_instance_uid"].startswith("2.25.")

    # BT6.271
    def test_manifest_has_no_phi_and_no_storage_details(self, api_client, shared):
        study, _, token = shared
        instance = Instance.objects.filter(study=study).first()

        text = json.dumps(api_client.get(manifestUrl(token)).json())

        for needle in (
            SAMPLE_MRN,
            PLANTED_MRN,
            NAME_MARKER,
            BIRTH_TEXT,
            "1943-05-17",
            study.order.accession_number,
            str(instance.pk),
            instance.dicom_key,
            instance.sop_instance_uid,
            study.study_instance_uid,
        ):
            assert needle not in text, needle
        for key in ("birth", "dicom_key", "sha256", "mrn"):
            assert key not in text.lower()

    # BT6.272
    def test_headers_are_safe(self, api_client, shared):
        resp = api_client.get(manifestUrl(shared[2]))

        assert "no-store" in resp["Cache-Control"]
        assert resp["X-Content-Type-Options"] == "nosniff"
        assert resp["Content-Type"].startswith("application/json")

    # BT6.273
    def test_each_fetch_is_audited_and_counted_without_the_token(
        self, api_client, shared
    ):
        _, dispatch, token = shared

        api_client.get(manifestUrl(token))
        api_client.get(manifestUrl(token))

        rows = AuditLog.objects.filter(action=audit_actions.SHARE_TOKEN_FETCH)
        assert rows.count() == 2
        share = ShareToken.objects.get(dispatch=dispatch)
        assert share.fetch_count == 2 and share.last_fetched_at
        for row in rows:
            assert row.changes == {"file": "manifest"} and row.category == "read"
            assert row.target_repr == str(share.pk)
            assert token not in f"{row.changes} {row.target_repr} {row.user_agent}"

    # BT6.274
    def test_manifest_is_the_same_for_every_caller(
        self, api_client, shared, radiologist
    ):
        _, _, token = shared

        anon = api_client.get(manifestUrl(token)).json()["data"]
        staff = radiologist[1].get(manifestUrl(token)).json()["data"]

        assert anon == staff  # token only: no user identity changes the output

    # BT6.275
    def test_comparison_free_link_lists_only_current_series(self, api_client, shared):
        data = api_client.get(manifestUrl(shared[2])).json()["data"]

        assert {s["part"] for s in data["series"]} == {"current"}

    # BT6.276
    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    def test_write_methods_are_405(self, api_client, shared, method):
        assert getattr(api_client, method)(manifestUrl(shared[2])).status_code == 405


@pytest.mark.django_db
class TestTokenEnumeration:
    """Unknown, malformed and expired tokens all get the same 404."""

    def baseline(self, api_client):
        resp = api_client.get(manifestUrl("A" * 43))
        assert resp.status_code == 404
        return resp.json()

    # BT6.280
    @pytest.mark.parametrize(
        "token",
        [
            "A" * 43,  # well formed, unknown
            "short",
            "a" * 19,
            "a" * 129,
            "a" * 40 + "!",
            "..%2f..%2fadmin",
            "tok en" + "x" * 30,
            "ünïcödé" + "x" * 30,
            "'; DROP TABLE x;--" + "x" * 20,
        ],
    )
    def test_manifest_404_is_identical(self, api_client, shared, token):
        expected = self.baseline(api_client)

        resp = api_client.get(manifestUrl(token))

        assert resp.status_code == 404 and resp.json() == expected
        assert not AuditLog.objects.filter(
            action=audit_actions.SHARE_TOKEN_FETCH
        ).exists()

    # BT6.281
    def test_instance_404_is_identical_for_unknown_token_and_unknown_n(
        self, api_client, shared
    ):
        _, _, token = shared
        unknown_token = api_client.get(instanceUrl("B" * 43, 1))
        unknown_n = api_client.get(instanceUrl(token, 99))
        zero = api_client.get(instanceUrl(token, 0))
        huge = api_client.get(instanceUrl(token, 10**12))

        assert {r.status_code for r in (unknown_token, unknown_n, zero, huge)} == {404}
        assert unknown_token.json() == unknown_n.json() == zero.json() == huge.json()

    # BT6.282
    def test_flipping_one_character_of_a_real_token_is_a_404(self, api_client, shared):
        token = shared[2]
        flipped = token[:-1] + ("A" if token[-1] != "A" else "B")

        assert api_client.get(manifestUrl(flipped)).status_code == 404
        assert api_client.get(instanceUrl(flipped, 1)).status_code == 404
        assert api_client.get(manifestUrl(token.lower())).status_code in (200, 404)

    # BT6.283
    def test_expiry_boundary(self, api_client, shared):
        _, dispatch, token = shared
        expected = self.baseline(api_client)

        ShareToken.objects.update(expires_at=timezone.now() + timedelta(seconds=30))
        assert api_client.get(manifestUrl(token)).status_code == 200
        ShareToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        expired = api_client.get(manifestUrl(token))
        expired_instance = api_client.get(instanceUrl(token, 1))

        assert expired.status_code == 404 and expired.json() == expected
        assert expired_instance.status_code == 404
        assert expired_instance.json() == expected
        # an expired fetch is not a successful read: nothing more is audited
        assert (
            AuditLog.objects.filter(action=audit_actions.SHARE_TOKEN_FETCH).count() == 1
        )

    # BT6.284
    def test_a_stored_hash_is_not_a_usable_token(self, api_client, shared):
        _, dispatch, token = shared
        token_hash = ShareToken.objects.get(dispatch=dispatch).token_hash

        assert token_hash != token
        assert api_client.get(manifestUrl(token_hash)).status_code == 404

    # BT6.285
    def test_token_is_nowhere_in_the_admin_responses(self, radiologist, shared):
        study, dispatch, token = shared
        from app_exchange.test_utils import dispatchesUrl

        text = radiologist[1].get(dispatchesUrl(study.pk)).content.decode()

        assert token not in text

    # BT6.286
    def test_no_throttle_state_or_user_leaks_through_404_timing_fields(
        self, api_client, shared
    ):
        resp = api_client.get(manifestUrl("C" * 43))

        assert set(resp.json()) == {"msg", "code"}  # no hint of why


@pytest.mark.django_db
class TestInstanceStream:
    # BT6.290
    def test_streamed_file_is_deidentified(self, api_client, shared):
        study, dispatch, token = shared

        resp, ds = fetch(api_client, token)

        assert resp["Content-Type"] == "application/dicom"
        assert ds.PatientIdentityRemoved == "YES"
        manifest = ShareToken.objects.get(dispatch=dispatch).manifest
        family, given = manifest["patient"]["name"].split("^")
        assert str(ds.PatientName) == f"{family}^{given}"
        assert ds.PatientID == manifest["patient"]["id"]
        assert ds.PatientID.startswith("PSN-") and ds.PatientSex == "F"
        assert ds.PatientAge == "082Y"
        assert ds.AccessionNumber == manifest["accession"]
        assert findDobLeaks(ds, date(1943, 5, 17)) == []
        for forbidden in (
            "PatientBirthDate",
            "PatientBirthTime",
            "OtherPatientIDs",
            "InstitutionName",
            "ImageComments",
            "StudyTime",
        ):
            assert forbidden not in ds, forbidden
        assert not any(element.tag.is_private for element in ds.iterall())
        assert ds.StudyDate == "20260101"  # the year only
        assert ds.ReferringPhysicianName == ""

    # BT6.291
    def test_no_planted_value_survives_anywhere_in_the_bytes(self, api_client, shared):
        resp, _ = fetch(api_client, shared[2])

        for needle in (
            BIRTH_TEXT,
            "1943-05-17",
            NAME_MARKER,
            PLANTED_MRN,
            SAMPLE_MRN,
            "OLD-ZZ-1",
            "Synthetic General",
            "SYNTHETIC CREATOR",
            "ACC-TEST",
        ):
            assert needle.encode() not in resp.content, needle
        assert shared[0].study_instance_uid.encode() not in resp.content

    # BT6.292
    @pytest.mark.parametrize(
        "birth, expected",
        [("1930-01-01", "090Y"), ("1936-03-01", "090Y"), ("1936-03-02", "089Y")],
    )
    def test_age_band_in_dicom_age_format(
        self, radiologist, api_client, birth, expected
    ):
        old = makePatient(radiologist[0], birth_date=birth, sex="M")
        _, _, token = build(radiologist, old)

        _, ds = fetch(api_client, token)

        assert ds.PatientAge == expected  # exam day 2026-03-01: 90 from 1936-03-01
        assert findDobLeaks(ds, date.fromisoformat(birth)) == []
        assert ds.PatientSex == "M"

    # BT6.293
    def test_uids_are_deterministic_and_match_the_manifest(self, api_client, shared):
        study, _, token = shared
        manifest = api_client.get(manifestUrl(token)).json()["data"]
        first = manifest["series"][0]

        _, one = fetch(api_client, token, 1)
        _, two = fetch(api_client, token, 1)

        assert one.SOPInstanceUID == two.SOPInstanceUID
        assert one.SOPInstanceUID == first["instances"][0]["sop_instance_uid"]
        assert one.SeriesInstanceUID == first["series_instance_uid"]
        assert one.SeriesInstanceUID == two.SeriesInstanceUID
        assert one.StudyInstanceUID == two.StudyInstanceUID
        assert one.StudyInstanceUID != study.study_instance_uid
        assert one.file_meta.MediaStorageSOPInstanceUID == one.SOPInstanceUID

    # BT6.294
    def test_one_study_uid_and_distinct_series_and_sop_uids(self, api_client, shared):
        datasets = [fetch(api_client, shared[2], n)[1] for n in range(1, 7)]

        assert len({d.StudyInstanceUID for d in datasets}) == 1
        assert len({d.SeriesInstanceUID for d in datasets}) == 6
        assert len({d.SOPInstanceUID for d in datasets}) == 6

    # BT6.295
    def test_every_fetch_is_audited_with_the_image_number(self, api_client, shared):
        _, dispatch, token = shared

        fetch(api_client, token, 2)
        fetch(api_client, token, 2)
        fetch(api_client, token, 3)

        rows = AuditLog.objects.filter(action=audit_actions.SHARE_TOKEN_FETCH)
        assert sorted(r.changes["n"] for r in rows) == [2, 2, 3]
        assert all(r.changes["file"] == "instance" for r in rows)
        assert ShareToken.objects.get(dispatch=dispatch).fetch_count == 3
        for row in rows:
            assert token not in f"{row.target_repr} {row.changes}"

    # BT6.296
    def test_headers_are_no_store_and_nosniff(self, api_client, shared):
        resp, _ = fetch(api_client, shared[2])

        assert "no-store" in resp["Cache-Control"]
        assert resp["X-Content-Type-Options"] == "nosniff"

    # BT6.297
    def test_stored_files_never_change_by_a_fetch(self, api_client, shared):
        study, _, token = shared
        before = {i.pk: (i.dicom_key, sha(i.dicom_key)) for i in study.instances.all()}

        for n in range(1, 7):
            fetch(api_client, token, n)

        for instance in Instance.objects.filter(study=study):
            key, digest = before[instance.pk]
            assert instance.dicom_key == key and sha(key) == digest
        stored = pydicom.dcmread(default_storage.path(instance.dicom_key))
        assert BIRTH_TEXT in str(stored.PatientBirthDate)  # still the planted original

    # BT6.298
    def test_dicom_accept_header_does_not_cause_406(self, api_client, shared):
        resp = api_client.get(
            instanceUrl(shared[2], 1), HTTP_ACCEPT="application/dicom"
        )

        assert resp.status_code == 200

    # BT6.299
    @pytest.mark.parametrize("state", ["deleted", "processing", "rejected"])
    def test_an_image_gone_after_sending_is_404_not_500(
        self, api_client, shared, state
    ):
        study, _, token = shared
        target = Instance.objects.filter(study=study).order_by("series__display_order")[
            0
        ]
        change = (
            {"deleted_at": timezone.now()} if state == "deleted" else {"status": state}
        )
        Instance.objects.filter(pk=target.pk).update(**change)

        resp = api_client.get(instanceUrl(token, 1))

        assert resp.status_code == 404
        assert api_client.get(instanceUrl(token, 2)).status_code == 200

    # BT6.300
    def test_missing_stored_file_is_404_not_500(self, api_client, shared):
        study, _, token = shared
        for instance in study.instances.all():
            default_storage.delete(instance.dicom_key)

        assert api_client.get(instanceUrl(token, 1)).status_code == 404

    # BT6.302
    def test_successful_fetches_log_no_token_or_phi(self, api_client, shared, caplog):
        _, _, token = shared

        with caplog.at_level(logging.DEBUG):
            fetch(api_client, token, 1)
            api_client.get(manifestUrl(token))

        for needle in (token, NAME_MARKER, SAMPLE_MRN, PLANTED_MRN, BIRTH_TEXT):
            assert needle not in caplog.text

    # BT6.303
    def test_a_staff_login_changes_nothing(self, radiologist, api_client, shared):
        _, anon = fetch(api_client, shared[2], 1)
        _, staff = fetch(radiologist[1], shared[2], 1)

        assert anon.PatientName == staff.PatientName
        assert anon.SOPInstanceUID == staff.SOPInstanceUID


@pytest.mark.django_db
class TestPathAbuse:
    # BT6.310
    @pytest.mark.parametrize(
        "suffix",
        [
            "/instances/1/../2",
            "/instances/../..",
            "/instances/%2e%2e",
            "/instances/1.dcm",
            "/instances/1%00",
            "/instances/-1",
            "/instances/1e3",
            "/instances/0x1",
            "/instances/ 1",
            "/instances/1/extra",
            "/../shared",
            "//instances/1",
            "/instances/",
        ],
    )
    def test_odd_paths_never_serve_a_file(self, api_client, shared, suffix):
        resp = api_client.get(f"/exchange/v1/shared/{shared[2]}{suffix}")

        assert resp.status_code in (301, 404, 405)
        assert b"DICM" not in resp.content

    # BT6.311
    def test_the_stored_path_of_an_image_is_not_reachable_through_the_token(
        self, api_client, shared
    ):
        study, _, token = shared
        instance = Instance.objects.filter(study=study).first()

        for path in (instance.dicom_key, f"../{instance.dicom_key}"):
            resp = api_client.get(f"/exchange/v1/shared/{path}")
            assert resp.status_code == 404

    # BT6.312
    def test_a_query_string_cannot_change_the_output(self, api_client, shared):
        plain, _ = fetch(api_client, shared[2], 1)

        resp = api_client.get(
            instanceUrl(shared[2], 1),
            {"patient_name": NAME_MARKER, "raw": "1", "format": "json", "n": "2"},
        )

        assert resp.status_code == 200 and resp.content == plain.content
        assert NAME_MARKER.encode() not in resp.content

    # BT6.313
    def test_malformed_cookie_or_auth_header_is_ignored(self, api_client, shared):
        api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")

        resp = api_client.get(manifestUrl(shared[2]))

        assert resp.status_code in (200, 401)

    # BT6.314
    def test_a_link_never_serves_another_dispatchs_images(
        self, radiologist, patient, api_client
    ):
        _, _, token_a = build(radiologist, patient)
        other_patient = makePatient(radiologist[0], birth_date="1950-01-01", sex="M")
        study_b, _, token_b = build(radiologist, other_patient)

        a = fetch(api_client, token_a, 1)[1]
        b = fetch(api_client, token_b, 1)[1]

        assert a.PatientID != b.PatientID
        assert a.StudyInstanceUID != b.StudyInstanceUID
        assert api_client.get(instanceUrl(token_a, 7)).status_code == 404
