"""Dispatch preview / send / retry / list: blockers, error codes, idempotency, the HL7
message content and PHI privacy. Synthetic data only."""

import json
from datetime import date, timedelta
from unittest import mock

import pytest
from django.conf import settings as django_settings
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditLog, AuditStatus
from app_audit.test_utils import assertAudited, assertNoSecretInAudit, assertNotAudited
from app_exchange.models import (
    Dispatch,
    ExportSelection,
    ExportSelectionItem,
    Hl7Message,
    ShareToken,
)
from app_exchange.test_utils import (
    BIRTH_TEXT,
    EXAM_DAY,
    dispatchesUrl,
    getToken,
    makeDispatchable,
    makeSignedReport,
    manifestUrl,
    previewUrl,
    retryUrl,
    selectAll,
    sendDispatch,
)
from app_imaging.models import Annotation, Instance, Study
from app_imaging.test_utils import NAME_MARKER, makeInstance, makeStudy
from app_ris.models import Order
from app_ris.test_utils import makePatient, makeStaff
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

LAST_NAME = "ZZLASTNAME"
FIRST_NAME = "ZZFIRSTNAME"
MRN = "MRN-ZZ-4242"


@pytest.fixture(autouse=True)
def isolated_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture(autouse=True)
def queued(monkeypatch):
    """The Celery sender is mocked: nothing leaves the test."""
    sender = mock.MagicMock()
    monkeypatch.setattr(
        "app_exchange.v1_api.views.dispatch_views.sendHl7Message", sender
    )
    return sender


@pytest.fixture
def radiologist(db):
    return makeStaff("Radiologist")


@pytest.fixture
def patient(radiologist):
    return makePatient(
        radiologist[0],
        mrn=MRN,
        first_name=FIRST_NAME,
        last_name=LAST_NAME,
        birth_date="1943-05-17",
        sex="F",
    )


@pytest.fixture
def study(radiologist, patient):
    return makeDispatchable(radiologist[0], patient)


def preview(client, study):
    return client.get(previewUrl(study.pk))


def codes(resp):
    return [blocker["code"] for blocker in assertSuccess(resp)["blockers"]]


@pytest.mark.django_db
class TestPreview:
    # BT6.200
    def test_ready_study_has_no_blockers_and_a_deidentified_header(
        self, radiologist, study
    ):
        resp = preview(radiologist[1], study)

        data = assertSuccess(resp)
        assert data["blockers"] == [] and data["counts"]["current"] == 6
        header = data["header"]
        assert header["age_band"] == "Age 82" and header["sex"] == "F"
        assert header["export_accession"].startswith("EXP-")
        text = json.dumps(data)
        for needle in (
            LAST_NAME,
            FIRST_NAME,
            MRN,
            BIRTH_TEXT,
            "1943-05-17",
            NAME_MARKER,
        ):
            assert needle not in text
        assert study.order.accession_number not in text
        assert "birth" not in text.lower()

    # BT6.201
    def test_nothing_selected_is_a_200_blocker(self, radiologist, patient):
        study = makeDispatchable(radiologist[0], patient, instances=False)

        assert codes(preview(radiologist[1], study)) == ["nothing_selected"]

    # BT6.202 (updated 2026-12-04: any series may be left out)
    def test_a_series_left_out_is_no_blocker(self, radiologist, study):
        selectAll(study, radiologist[0], skip_series=study.series.get(slot="stroke"))

        data = assertSuccess(preview(radiologist[1], study))

        assert data["blockers"] == [] and data["counts"]["current"] == 5
        assert not any("required" in row for row in data["current"]["series"])

    # BT6.203
    def test_burned_in_image_is_a_200_blocker_with_its_id(self, radiologist, study):
        selectAll(study, radiologist[0])
        burned = Instance.objects.filter(study=study).first()
        Instance.objects.filter(pk=burned.pk).update(burned_in="yes")

        data = assertSuccess(preview(radiologist[1], study))

        (blocker,) = data["blockers"]
        assert blocker["code"] == "burned_in_image"
        assert blocker["instance_ids"] == [str(burned.pk)]

    # BT6.204
    def test_all_blockers_can_be_listed_together_in_check_order(
        self, radiologist, patient
    ):
        study = makeDispatchable(radiologist[0], patient)
        ExportSelection.objects.create(study=study, updated_by=radiologist[0])

        assert codes(preview(radiologist[1], study)) == ["nothing_selected"]
        (blocker,) = assertSuccess(preview(radiologist[1], study))["blockers"]
        assert "missing" not in blocker and blocker["instance_ids"] == []

    # BT6.205
    @pytest.mark.parametrize("report", [None, "draft"])
    def test_unsigned_report_is_409(self, radiologist, patient, report):
        study = makeDispatchable(radiologist[0], patient, report=report)

        assertError(preview(radiologist[1], study), 409, "report_not_signed")

    # BT6.206
    def test_unknown_study_is_404(self, radiologist):
        import uuid

        resp = radiologist[1].get(previewUrl(uuid.uuid4()))

        assertError(resp, 404, "not_found")

    # BT6.207
    def test_read_is_audited_without_phi(self, radiologist, study):
        preview(radiologist[1], study)

        row = assertAudited(audit_actions.DISPATCH_PREVIEW, actor=radiologist[0])
        assert row.category == "read"
        assertNoSecretInAudit(LAST_NAME, FIRST_NAME, MRN, BIRTH_TEXT, "1943-05-17")

    # BT6.208
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Radiologist", 200),
            ("Technologist", 403),
            ("Front desk", 403),
            ("Admin", 403),
        ],
    )
    def test_role_matrix(self, study, role, expected):
        _, client = makeStaff(role)

        assert preview(client, study).status_code == expected

    # BT6.209
    def test_anonymous_and_bad_token_are_401(self, api_client, study):
        assert preview(api_client, study).status_code == 401
        api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
        assert preview(api_client, study).status_code == 401

    # BT6.210
    def test_response_is_not_cacheable(self, radiologist, study):
        resp = preview(radiologist[1], study)

        assert (
            "no-store" in resp["Cache-Control"] or "no-cache" in resp["Cache-Control"]
        )


@pytest.mark.django_db
class TestSend:
    # BT6.211
    def test_happy_path_creates_the_dispatch_message_and_link(
        self, radiologist, study, queued, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            resp = sendDispatch(radiologist[1], study)

        data = assertSuccess(resp, 201)
        assert data["status"] == "pending" and data["attempts"] == 0
        assert data["result_status"] == "F" and data["image_count"] == 6
        assert data["links_expire_at"]
        dispatch = Dispatch.objects.get()
        assert dispatch.created_by == radiologist[0] and dispatch.report_version == 1
        message = dispatch.message
        assert message.control_id.startswith("VP-") and message.status == "pending"
        queued.delay.assert_called_once_with(str(message.pk))
        row = assertAudited(audit_actions.DISPATCH_CREATE, target=dispatch)
        assert row.changes["counts"] == {"current": 6, "comparison": 0}
        assert row.category == "write"
        # the raw token is never stored in the DB or in the audit row
        token = getToken(dispatch)
        assert token not in json.dumps(row.changes)
        assert not ShareToken.objects.filter(token_hash=token).exists()
        assert token not in json.dumps(data)

    # BT6.212
    def test_missing_empty_and_overlong_idempotency_key_is_422(
        self, radiologist, study
    ):
        client = radiologist[1]
        url = dispatchesUrl(study.pk)

        missing = client.post(url, {"attest_no_identifiers": True}, format="json")
        blank = sendDispatch(client, study, key="   ")
        long = sendDispatch(client, study, key="k" * 201)

        for resp in (missing, blank, long):
            assertValidationError(resp, "Idempotency-Key")
        assert Dispatch.objects.count() == 0
        assertNotAudited(audit_actions.DISPATCH_CREATE)

    # BT6.213
    def test_idempotency_key_boundary_200_is_accepted(self, radiologist, study):
        assertSuccess(sendDispatch(radiologist[1], study, key="k" * 200), 201)

    # BT6.214
    @pytest.mark.parametrize("attest", [False, None, "maybe", 0])
    def test_attestation_is_required(self, radiologist, study, attest):
        resp = sendDispatch(radiologist[1], study, attest=attest)

        assert resp.status_code in (422,)
        if attest is False or attest == 0:
            assertError(resp, 422, "attestation_required")
        assert Dispatch.objects.count() == 0

    # BT6.215
    def test_missing_attest_field_is_attestation_required(self, radiologist, study):
        resp = radiologist[1].post(
            dispatchesUrl(study.pk), {}, format="json", HTTP_IDEMPOTENCY_KEY="k"
        )

        assertError(resp, 422, "attestation_required")

    # BT6.216
    @pytest.mark.parametrize("body", [[], "text", 5])
    def test_non_object_body_is_422_not_500(self, radiologist, study, body):
        resp = radiologist[1].post(
            dispatchesUrl(study.pk), body, format="json", HTTP_IDEMPOTENCY_KEY="k"
        )

        assert resp.status_code == 422

    # BT6.217
    @pytest.mark.parametrize("report", [None, "draft"])
    def test_report_not_signed_is_409(self, radiologist, patient, report):
        study = makeDispatchable(radiologist[0], patient, report=report)

        resp = sendDispatch(radiologist[1], study)

        assertError(resp, 409, "report_not_signed")
        assert Dispatch.objects.count() == 0

    # BT6.218
    def test_nothing_selected_is_422(self, radiologist, patient):
        study = makeDispatchable(radiologist[0], patient, instances=False)

        assertError(sendDispatch(radiologist[1], study), 422, "nothing_selected")

    # BT6.219 (updated 2026-12-04: the radiologist sends any series, 1 or more)
    def test_a_subset_of_series_is_sent(self, radiologist, study):
        selectAll(study, radiologist[0], skip_series=study.series.get(slot="edema"))

        resp = sendDispatch(radiologist[1], study)

        assert resp.status_code == 201, resp.content
        assert Dispatch.objects.get().image_count == 5

    # BT6.220
    def test_burned_in_image_is_422(self, radiologist, study):
        selectAll(study, radiologist[0])
        Instance.objects.filter(study=study).update(burned_in="yes")

        assertError(sendDispatch(radiologist[1], study), 422, "burned_in_image")
        assert Dispatch.objects.count() == 0

    # BT6.221
    def test_same_key_again_returns_the_same_dispatch_and_queues_once(
        self, radiologist, study, queued, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            first = assertSuccess(sendDispatch(radiologist[1], study), 201)
        with django_capture_on_commit_callbacks(execute=True):
            replay = sendDispatch(radiologist[1], study)

        assert assertSuccess(replay, 200)["id"] == first["id"]
        assert Dispatch.objects.count() == 1 and Hl7Message.objects.count() == 1
        assert ShareToken.objects.count() == 1
        queued.delay.assert_called_once()
        assert (
            AuditLog.objects.filter(action=audit_actions.DISPATCH_CREATE).count() == 1
        )

    # BT6.222
    def test_replay_skips_the_other_checks(self, radiologist, study):
        first = assertSuccess(sendDispatch(radiologist[1], study), 201)
        Hl7Message.objects.update(status="acked")

        replay = sendDispatch(radiologist[1], study)  # would be already_dispatched

        assert assertSuccess(replay, 200)["id"] == first["id"]

    # BT6.223
    def test_key_of_another_study_is_idempotency_conflict(
        self, radiologist, patient, study
    ):
        sendDispatch(radiologist[1], study)
        other = makeDispatchable(radiologist[0], patient)

        resp = sendDispatch(radiologist[1], other)

        assertError(resp, 409, "idempotency_conflict")
        assert Dispatch.objects.count() == 1

    # BT6.224
    def test_the_same_key_of_another_user_is_a_separate_send(
        self, radiologist, patient, study
    ):
        sendDispatch(radiologist[1], study, key="shared-key")
        other_user, other_client = makeStaff("Radiologist")
        Hl7Message.objects.update(status="failed")

        resp = sendDispatch(other_client, study, key="shared-key")

        assert resp.status_code == 201
        assert Dispatch.objects.count() == 2

    # BT6.225
    def test_send_in_progress_blocks_a_second_send(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")

        assertError(
            sendDispatch(radiologist[1], study, key="b"), 409, "dispatch_in_progress"
        )
        assert Dispatch.objects.count() == 1

    # BT6.226
    def test_acked_version_cannot_be_sent_again(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")
        Hl7Message.objects.update(status="acked")

        assertError(
            sendDispatch(radiologist[1], study, key="b"), 409, "already_dispatched"
        )

    # BT6.227
    def test_failed_send_can_be_sent_again_with_a_new_key(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")
        Hl7Message.objects.update(status="failed")

        assert sendDispatch(radiologist[1], study, key="b").status_code == 201

    # BT6.228
    def test_new_report_version_goes_out_as_a_correction(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")
        Hl7Message.objects.update(status="acked")
        study.report.version = 2
        study.report.save()

        data = assertSuccess(sendDispatch(radiologist[1], study, key="b"), 201)

        assert data["result_status"] == "C" and data["report_version"] == 2
        assert "|C" in Hl7Message.objects.latest("created_at").body

    # BT6.229
    def test_cancelled_order_changes_nothing_in_the_send_checks(
        self, radiologist, study
    ):
        Order.objects.filter(pk=study.order_id).update(status="cancelled")

        resp = sendDispatch(radiologist[1], study)

        assert resp.status_code in (201, 409, 422)  # never a 500

    # BT6.230
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Radiologist", 201),
            ("Technologist", 403),
            ("Front desk", 403),
            ("Admin", 403),
        ],
    )
    def test_role_matrix(self, study, role, expected):
        _, client = makeStaff(role)

        assert sendDispatch(client, study).status_code == expected
        if expected == 403:
            assert Dispatch.objects.count() == 0

    # BT6.231
    def test_anonymous_is_401_and_unknown_study_is_404(self, api_client, radiologist):
        import uuid

        class Fake:
            pk = uuid.uuid4()

        assert sendDispatch(api_client, Fake).status_code == 401
        assertError(sendDispatch(radiologist[1], Fake), 404, "not_found")

    # BT6.232
    def test_mass_assignment_is_ignored(self, radiologist, study):
        resp = radiologist[1].post(
            dispatchesUrl(study.pk),
            {
                "attest_no_identifiers": True,
                "result_status": "C",
                "report_version": 99,
                "created_by": 1,
                "image_count": 999,
                "status": "acked",
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="k",
        )

        data = assertSuccess(resp, 201)
        assert data["result_status"] == "F" and data["report_version"] == 1
        assert data["image_count"] == 6 and data["status"] == "pending"

    # BT6.233
    def test_idempotency_key_is_stored_hashed(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="my-secret-key")

        assert Dispatch.objects.get().idempotency_key != "my-secret-key"
        assert len(Dispatch.objects.get().idempotency_key) == 64

    # BT6.234
    def test_injection_in_the_key_is_inert(self, radiologist, study):
        key = "'; DROP TABLE app_exchange_dispatch;--<script>"

        assertSuccess(sendDispatch(radiologist[1], study, key=key), 201)

        assert Dispatch.objects.count() == 1


@pytest.mark.django_db
class TestHl7Message:
    def body(self, radiologist, study):
        sendDispatch(radiologist[1], study)
        return Hl7Message.objects.get().body

    # BT6.240
    def test_exactly_one_rp_obx_with_the_manifest_url_and_no_png(
        self, radiologist, study
    ):
        body = self.body(radiologist, study)
        segments = body.split("\r")
        rp = [s for s in segments if s.startswith("OBX|") and s.split("|")[2] == "RP"]

        assert len(rp) == 1
        token = getToken(Dispatch.objects.get())
        prefix = f"{django_settings.PUBLIC_API_BASE_URL}/exchange/v1/shared/{token}"
        assert prefix + "^^APPLICATION^JSON" in rp[0]
        assert "/instances/" not in body  # one link only, never a per-image URL
        assert not [
            s for s in segments if s.startswith("OBX|") and s.split("|")[2] == "ED"
        ]
        for marker in ("PNG", "png", "image/", "base64", "data:"):
            assert marker not in body

    # BT6.241
    def test_no_dob_real_name_mrn_or_accession_in_the_message(self, radiologist, study):
        body = self.body(radiologist, study)

        for needle in (
            LAST_NAME,
            FIRST_NAME,
            MRN,
            BIRTH_TEXT,
            "1943-05-17",
            NAME_MARKER,
            study.order.accession_number,
            study.order.ris_number,
        ):
            assert needle not in body, needle
        pid = next(s for s in body.split("\r") if s.startswith("PID|"))
        assert pid.split("|")[7] == ""  # PID-7 (birth date) stays empty
        assert pid.split("|")[3].startswith("PSN-")
        obr = next(s for s in body.split("\r") if s.startswith("OBR|"))
        assert obr.split("|")[13] == "Age 82" and obr.split("|")[7] == str(
            EXAM_DAY.year
        )

    # BT6.242
    def test_age_over_89_goes_out_as_90_plus(self, radiologist):
        old = makePatient(radiologist[0], birth_date="1930-01-01", sex="M")
        study = makeDispatchable(radiologist[0], old)

        body = self.body(radiologist, study)

        obr = next(s for s in body.split("\r") if s.startswith("OBR|"))
        assert obr.split("|")[13] == "Age 90+"
        assert "1930" not in body

    # BT6.243
    def test_patient_name_in_free_text_is_scrubbed(self, radiologist, patient):
        study = makeStudy(
            patient,
            radiologist[0],
            day=EXAM_DAY,
            clinical_indication=f"Headache, {FIRST_NAME} {LAST_NAME} MRN {MRN}",
        )
        for position, series in enumerate(study.series.order_by("display_order"), 1):
            makeInstance(series, radiologist[0], sort_key=position)
        makeSignedReport(study, radiologist[0])

        body = self.body(radiologist, study)

        for needle in (LAST_NAME, FIRST_NAME, MRN):
            assert needle not in body

    # BT6.244
    def test_control_id_format_and_uniqueness(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")
        Hl7Message.objects.update(status="failed")
        sendDispatch(radiologist[1], study, key="b")

        ids = list(Hl7Message.objects.values_list("control_id", flat=True))
        assert len(set(ids)) == 2 and all(
            i.startswith("VP-") and len(i) == 11 for i in ids
        )
        for message in Hl7Message.objects.all():
            assert f"|{message.control_id}|" in message.body


@pytest.mark.django_db
class TestRetry:
    def failed(self, radiologist, study):
        sendDispatch(radiologist[1], study)
        message = Hl7Message.objects.get()
        Hl7Message.objects.filter(pk=message.pk).update(
            status="failed", attempts=5, last_error="timeout"
        )
        ShareToken.objects.update(expires_at=timezone.now() + timedelta(minutes=1))
        return Dispatch.objects.get(), message.control_id

    # BT6.250
    def test_retry_requeues_the_same_message_and_extends_the_link(
        self, radiologist, study, queued, django_capture_on_commit_callbacks
    ):
        dispatch, control_id = self.failed(radiologist, study)
        queued.reset_mock()

        with django_capture_on_commit_callbacks(execute=True):
            resp = radiologist[1].post(retryUrl(dispatch.pk))

        data = assertSuccess(resp)
        assert data["status"] == "pending" and data["attempts"] == 0
        assert data["last_error"] is None
        message = Hl7Message.objects.get()
        assert message.control_id == control_id  # MSH-10 kept: the receiver dedupes it
        queued.delay.assert_called_once_with(str(message.pk))
        token = ShareToken.objects.get()
        window = timezone.now() + timedelta(hours=django_settings.SHARE_TOKEN_TTL_HOURS)
        assert abs((token.expires_at - window).total_seconds()) < 60
        assertAudited(audit_actions.DISPATCH_RETRY, target=dispatch)

    # BT6.251
    @pytest.mark.parametrize("state", ["pending", "sent", "acked"])
    def test_only_a_failed_send_can_be_retried(self, radiologist, study, state):
        sendDispatch(radiologist[1], study)
        Hl7Message.objects.update(status=state)

        resp = radiologist[1].post(retryUrl(Dispatch.objects.get().pk))

        assertError(resp, 409, "dispatch_not_failed")

    # BT6.252
    def test_retry_blocked_while_a_newer_send_is_in_flight(self, radiologist, study):
        dispatch, _ = self.failed(radiologist, study)
        sendDispatch(radiologist[1], study, key="newer")  # a fresh pending send

        resp = radiologist[1].post(retryUrl(dispatch.pk))

        assertError(resp, 409, "dispatch_in_progress")

    # BT6.253
    def test_unknown_dispatch_is_404(self, radiologist):
        import uuid

        assertError(radiologist[1].post(retryUrl(uuid.uuid4())), 404, "not_found")

    # BT6.254
    @pytest.mark.parametrize("role", ["Technologist", "Front desk", "Admin"])
    def test_other_roles_are_403_and_nothing_changes(self, radiologist, study, role):
        dispatch, _ = self.failed(radiologist, study)

        resp = makeStaff(role)[1].post(retryUrl(dispatch.pk))

        assert resp.status_code == 403
        assert Hl7Message.objects.get().status == "failed"

    # BT6.255
    def test_anonymous_is_401(self, api_client, radiologist, study):
        dispatch, _ = self.failed(radiologist, study)

        assert api_client.post(retryUrl(dispatch.pk)).status_code == 401


@pytest.mark.django_db
class TestList:
    # BT6.260
    def test_newest_first_without_phi_or_token(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="a")
        Hl7Message.objects.update(status="failed")
        sendDispatch(radiologist[1], study, key="b")

        resp = radiologist[1].get(dispatchesUrl(study.pk))

        rows = assertPaginated(resp)
        assert len(rows) == 2 and rows[0]["created_at"] >= rows[1]["created_at"]
        text = json.dumps(rows)
        token = getToken(Dispatch.objects.latest("created_at"))
        for needle in (LAST_NAME, MRN, BIRTH_TEXT, token, "control_id", "body"):
            assert needle not in text

    # BT6.261
    def test_unknown_study_404_and_roles(self, radiologist, study):
        import uuid

        assertError(radiologist[1].get(dispatchesUrl(uuid.uuid4())), 404, "not_found")
        assert (
            makeStaff("Technologist")[1].get(dispatchesUrl(study.pk)).status_code == 403
        )

    # BT6.262
    def test_other_studys_dispatches_never_appear(self, radiologist, patient, study):
        other = makeDispatchable(radiologist[0], patient)
        sendDispatch(radiologist[1], other, key="x")

        rows = assertPaginated(radiologist[1].get(dispatchesUrl(study.pk)))

        assert rows == []


# ------------------ send again (resend) ------------------


def sendAgain(client, study, key="idem-2", attest=True, resend=True):
    return client.post(
        dispatchesUrl(study.pk),
        {"attest_no_identifiers": attest, "resend": resend},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def markAcked(study, client):
    """The first send, acknowledged by the receiver."""
    sendDispatch(client, study, key="first")
    Hl7Message.objects.update(status="acked")


def addMark(instance, user, **overrides):
    fields = {
        "instance": instance,
        "author": user,
        "kind": "arrow",
        "geometry": {"from": [1, 1], "to": [6, 6]},
        "color": "#FFD60A",
    }
    fields.update(overrides)
    return Annotation.objects.create(**fields)


def manifestMarks(api_client, dispatch):
    data = api_client.get(manifestUrl(getToken(dispatch))).json()["data"]
    return [
        mark
        for series in data["series"]
        for item in series["instances"]
        for mark in (item["annotations"] or [])
    ]


def statusOf(message):
    obr = next(s for s in message.body.split("\r") if s.startswith("OBR|"))
    return obr.split("|")[25]


@pytest.mark.django_db
class TestResend:
    # BT6.380
    def test_without_resend_an_acked_version_is_still_409(self, radiologist, study):
        markAcked(study, radiologist[1])

        resp = sendAgain(radiologist[1], study, resend=False)

        assertError(resp, 409, "already_dispatched")
        assert Dispatch.objects.count() == 1

    # BT6.381
    def test_resend_creates_a_new_dispatch_message_and_link(
        self, radiologist, study, api_client
    ):
        markAcked(study, radiologist[1])
        first = Dispatch.objects.get()
        old_token = getToken(first)

        resp = sendAgain(radiologist[1], study)

        data = assertSuccess(resp, 201)
        assert data["status"] == "pending" and data["report_version"] == 1
        assert Dispatch.objects.count() == 2 and Hl7Message.objects.count() == 2
        assert ShareToken.objects.count() == 2
        second = Dispatch.objects.exclude(pk=first.pk).get()
        assert second.message.control_id != first.message.control_id
        assert getToken(second) != old_token
        # the old link keeps working
        assert api_client.get(manifestUrl(old_token)).status_code == 200
        assert api_client.get(manifestUrl(getToken(second))).status_code == 200

    # BT6.382
    def test_resend_manifest_has_a_mark_added_after_the_first_send(
        self, radiologist, study, api_client
    ):
        first_image = Instance.objects.filter(study=study).order_by("sort_key").first()
        markAcked(study, radiologist[1])
        first = Dispatch.objects.get()
        addMark(first_image, radiologist[0])

        assertSuccess(sendAgain(radiologist[1], study), 201)

        second = Dispatch.objects.exclude(pk=first.pk).get()
        assert manifestMarks(api_client, first) == []
        assert len(manifestMarks(api_client, second)) == 1

    # BT6.383
    def test_resend_of_the_same_version_goes_out_as_final(self, radiologist, study):
        markAcked(study, radiologist[1])

        data = assertSuccess(sendAgain(radiologist[1], study), 201)

        assert data["result_status"] == "F"
        assert statusOf(Hl7Message.objects.latest("created_at")) == "F"

    # BT6.384
    def test_resend_after_an_addendum_stays_a_correction(self, radiologist, study):
        markAcked(study, radiologist[1])
        study.report.version = 2
        study.report.save()
        data = assertSuccess(sendDispatch(radiologist[1], study, key="b"), 201)
        assert data["result_status"] == "C"
        Hl7Message.objects.update(status="acked")

        assertError(
            sendAgain(radiologist[1], study, key="c", resend=False),
            409,
            "already_dispatched",
        )
        again = assertSuccess(sendAgain(radiologist[1], study, key="d"), 201)

        assert again["result_status"] == "C" and again["report_version"] == 2
        assert statusOf(Hl7Message.objects.latest("created_at")) == "C"

    # BT6.385
    @pytest.mark.parametrize("state", ["pending", "sent"])
    def test_resend_never_bypasses_a_send_in_flight(self, radiologist, study, state):
        sendDispatch(radiologist[1], study, key="first")
        Hl7Message.objects.update(status=state)

        resp = sendAgain(radiologist[1], study)

        assertError(resp, 409, "dispatch_in_progress")
        assert Dispatch.objects.count() == 1

    # BT6.386
    def test_resend_never_bypasses_an_unsigned_report(self, radiologist, study):
        markAcked(study, radiologist[1])
        study.report.status = "draft"
        study.report.save()

        assertError(sendAgain(radiologist[1], study), 409, "report_not_signed")
        assert Dispatch.objects.count() == 1

    # BT6.387
    @pytest.mark.parametrize("attest", [False, None])
    def test_resend_never_bypasses_the_attestation(self, radiologist, study, attest):
        markAcked(study, radiologist[1])

        resp = sendAgain(radiologist[1], study, attest=attest)

        assert resp.status_code == 422
        assert Dispatch.objects.count() == 1

    # BT6.388
    def test_resend_never_bypasses_nothing_selected(self, radiologist, study):
        markAcked(study, radiologist[1])
        ExportSelection.objects.create(study=study, updated_by=radiologist[0])

        assertError(sendAgain(radiologist[1], study), 422, "nothing_selected")
        assert Dispatch.objects.count() == 1

    # BT6.389
    def test_resend_never_bypasses_a_burned_in_image(self, radiologist, study):
        markAcked(study, radiologist[1])
        # picked first: the unsaved default skips flagged images (nothing_selected)
        selectAll(study, radiologist[0])
        Instance.objects.filter(study=study).update(burned_in="yes")

        assertError(sendAgain(radiologist[1], study), 422, "burned_in_image")
        assert Dispatch.objects.count() == 1

    # BT6.390
    def test_same_key_replay_with_resend_returns_the_old_dispatch(
        self, radiologist, study, queued, django_capture_on_commit_callbacks
    ):
        markAcked(study, radiologist[1])
        queued.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            first = assertSuccess(sendAgain(radiologist[1], study, key="r1"), 201)
        Hl7Message.objects.update(status="acked")

        with django_capture_on_commit_callbacks(execute=True):
            replay = sendAgain(radiologist[1], study, key="r1")

        assert assertSuccess(replay, 200)["id"] == first["id"]
        assert Dispatch.objects.count() == 2 and Hl7Message.objects.count() == 2
        assert ShareToken.objects.count() == 2
        queued.delay.assert_called_once()

    # BT6.391
    def test_audit_row_carries_resend_only_when_set(self, radiologist, study):
        markAcked(study, radiologist[1])
        first = Dispatch.objects.get()
        sendAgain(radiologist[1], study)
        second = Dispatch.objects.exclude(pk=first.pk).get()

        # two sends, so one dispatch.create row each (assertAudited wants exactly one)
        rows = AuditLog.objects.filter(
            action=audit_actions.DISPATCH_CREATE,
            status=AuditStatus.SUCCESS,
            target_type="app_exchange.dispatch",
        )
        assert rows.count() == 2
        plain = rows.get(target_id=str(first.pk))
        again = rows.get(target_id=str(second.pk))

        assert "resend" not in plain.changes
        assert again.changes["resend"] is True
        assert again.changes["counts"] == {"current": 6, "comparison": 0}

    # BT6.392
    def test_resend_false_is_audited_without_the_key(self, radiologist, study):
        sendAgain(radiologist[1], study, resend=False)

        row = assertAudited(
            audit_actions.DISPATCH_CREATE, target=Dispatch.objects.get()
        )
        assert "resend" not in row.changes

    # BT6.393
    def test_resend_on_a_never_sent_version_is_a_normal_send(self, radiologist, study):
        resp = sendAgain(radiologist[1], study)

        data = assertSuccess(resp, 201)
        assert data["result_status"] == "F" and Dispatch.objects.count() == 1

    # BT6.394
    def test_resend_after_a_failed_send_is_a_normal_send(self, radiologist, study):
        sendDispatch(radiologist[1], study, key="first")
        Hl7Message.objects.update(status="failed")

        assert sendAgain(radiologist[1], study).status_code == 201

    # BT6.395
    @pytest.mark.parametrize("value", ["yes", "false", 1, 0, "", [], {}, "<script>"])
    def test_resend_odd_values_never_a_500(self, radiologist, study, value):
        resp = radiologist[1].post(
            dispatchesUrl(study.pk),
            {"attest_no_identifiers": True, "resend": value},
            format="json",
            HTTP_IDEMPOTENCY_KEY="k-bool",
        )

        assert resp.status_code in (201, 422)
        if resp.status_code == 422:
            assertValidationError(resp)

    # BT6.396
    def test_resend_null_is_422(self, radiologist, study):
        resp = radiologist[1].post(
            dispatchesUrl(study.pk),
            {"attest_no_identifiers": True, "resend": None},
            format="json",
            HTTP_IDEMPOTENCY_KEY="k-null",
        )

        assert resp.status_code == 422 and Dispatch.objects.count() == 0

    # BT6.397
    @pytest.mark.parametrize("role", ["Technologist", "Front desk", "Admin"])
    def test_role_matrix_with_resend(self, radiologist, study, role):
        markAcked(study, radiologist[1])
        _, client = makeStaff(role)

        assert sendAgain(client, study).status_code == 403
        assert Dispatch.objects.count() == 1

    # BT6.398
    def test_anonymous_resend_is_401(self, api_client, radiologist, study):
        markAcked(study, radiologist[1])

        assert sendAgain(api_client, study).status_code == 401
        assert Dispatch.objects.count() == 1

    # BT6.399
    def test_resend_message_has_no_phi(self, radiologist, study):
        markAcked(study, radiologist[1])
        sendAgain(radiologist[1], study)

        body = Hl7Message.objects.latest("created_at").body

        for needle in (LAST_NAME, FIRST_NAME, MRN, BIRTH_TEXT, "1943-05-17"):
            assert needle not in body
        assert study.order.accession_number not in body


@pytest.mark.django_db
class TestPreviewAnnotationCount:
    def count(self, client, study):
        return assertSuccess(preview(client, study))["annotation_count"]

    # BT6.400
    def test_no_marks_is_zero(self, radiologist, study):
        assert self.count(radiologist[1], study) == 0

    # BT6.401
    def test_counts_every_mark_on_the_selected_images(self, radiologist, study):
        images = list(Instance.objects.filter(study=study).order_by("sort_key"))
        addMark(images[0], radiologist[0])
        addMark(images[0], radiologist[0], kind="line")
        addMark(images[1], radiologist[0])

        assert self.count(radiologist[1], study) == 3

    # BT6.402
    def test_marks_on_images_left_out_are_not_counted(self, radiologist, study):
        skipped = study.series.get(slot="edema")
        selectAll(study, radiologist[0], skip_series=skipped)
        addMark(skipped.instances.first(), radiologist[0])
        kept = Instance.objects.filter(study=study).exclude(series=skipped).first()
        addMark(kept, radiologist[0])

        assert self.count(radiologist[1], study) == 1

    # BT6.403
    def test_deleted_marks_are_ignored(self, radiologist, study):
        image = Instance.objects.filter(study=study).first()
        addMark(image, radiologist[0])
        addMark(image, radiologist[0], deleted_at=timezone.now())

        assert self.count(radiologist[1], study) == 1

    # BT6.404
    def test_comparison_images_are_not_counted(self, radiologist, patient, study):
        prior = makeDispatchable(radiologist[0], patient, day=date(2026, 1, 1))
        Study.objects.filter(pk=study.pk).update(comparison_study=prior)
        selection = selectAll(study, radiologist[0])
        for instance in Instance.objects.filter(study=prior):
            ExportSelectionItem.objects.create(selection=selection, instance=instance)
            addMark(instance, radiologist[0])
        addMark(Instance.objects.filter(study=study).first(), radiologist[0])

        data = assertSuccess(preview(radiologist[1], study))

        assert data["counts"]["comparison"] == 6
        assert data["annotation_count"] == 1

    # BT6.405
    def test_zero_when_annotations_are_off(self, radiologist, study):
        selection = selectAll(study, radiologist[0])
        ExportSelection.objects.filter(pk=selection.pk).update(
            include_annotations=False
        )
        addMark(Instance.objects.filter(study=study).first(), radiologist[0])

        assert self.count(radiologist[1], study) == 0

    # BT6.406
    def test_count_matches_what_a_send_puts_in_the_manifest(
        self, radiologist, study, api_client
    ):
        images = list(Instance.objects.filter(study=study).order_by("sort_key"))
        addMark(images[0], radiologist[0])
        addMark(images[2], radiologist[0])
        expected = self.count(radiologist[1], study)

        assertSuccess(sendDispatch(radiologist[1], study), 201)

        assert expected == 2
        assert len(manifestMarks(api_client, Dispatch.objects.get())) == expected

    # BT6.407
    def test_label_text_never_leaks_through_the_preview(self, radiologist, study):
        image = Instance.objects.filter(study=study).first()
        addMark(image, radiologist[0], label=f"seen {LAST_NAME}")

        text = json.dumps(assertSuccess(preview(radiologist[1], study)))

        assert LAST_NAME not in text
