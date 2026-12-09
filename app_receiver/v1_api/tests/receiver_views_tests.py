"""Receiver API: HL7 inbox, message list/detail (`has_images`, raw token masking),
manifest and instance endpoints (the share-link fetch is mocked), SSRF guard,
permissions. Synthetic data only. No core clinical app is imported (ADR-5)."""

import itertools
import json
import uuid
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from app_audit.models import AuditLog
from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_receiver.hl7_tests import BASE, FULL_MESSAGE, TOKEN, buildMessage
from app_receiver.models import ReceiverMessage
from app_receiver.utils import FetchError
from utils_common.test_utils import assertError, assertPaginated, assertSuccess

KEY = "k" * 32
LINK = BASE + TOKEN
CONTROL_ID = "VP-7F3K9Q2M"
FETCH = "app_receiver.v1_api.views.messages_views.fetchShared"
DICOM = b"\0" * 128 + b"DICM" + b"synthetic"
LIST_KEYS = {
    "id",
    "received_at",
    "pseudonym_name",
    "pseudonym_code",
    "accession",
    "result_status",
    "has_images",
}
DETAIL_KEYS = LIST_KEYS | {
    "control_id",
    "message_type",
    "sex",
    "procedure",
    "age_band",
    "exam_year",
    "report_year",
    "comparison_exam_year",
    "clinical_info",
    "report_sections",
    "raw",
}
CLEAN_MANIFEST = {
    "accession": "EXP-4H8D2K",
    "expires_at": "2026-12-04T10:00:00Z",
    "image_count": 2,
    "series": [
        {
            "part": "current",
            "study_instance_uid": "2.25.1",
            "series_instance_uid": "2.25.2",
            "description": "AX DWI",
            "modality": "MR",
            "series_number": 3,
            "label": "AX DWI and ADC",
            "instances": [
                {
                    "n": n,
                    "sop_instance_uid": f"2.25.{n}0",
                    "rows": 8,
                    "columns": 8,
                    "annotations": None,
                }
                for n in (1, 2)
            ],
        }
    ],
}
# strictly increasing received_at: the Windows clock can repeat a value, and
# ordering ties are broken by the random UUID
RECEIVED_ORDER = itertools.count()


@pytest.fixture(autouse=True)
def receiver_settings(settings):
    settings.RECEIVER_ALLOWED_IMAGE_BASE = BASE
    settings.RECEIVER_INBOX_API_KEY = KEY
    settings.DEBUG = True  # no DNS lookups


def makeUser(role):
    call_command("seed_clinical_roles", verbosity=0)
    email = f"{uuid.uuid4().hex[:10]}@example.com"
    user = User.objects.create_user(
        email=email,
        username=email,
        password="testpass123",
        first_name="Staff",
        last_name="Member",
        user_type=UserTypeEnum.ADMIN.value,
    )
    user.groups.add(Group.objects.get(name=role))
    client = APIClient()
    token = str(RefreshToken.for_user(user).access_token)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return user, client


@pytest.fixture
def radiologist(db):
    return makeUser("Radiologist")


def makeMessage(link=LINK, **fields):
    values = {
        "control_id": f"VP-{uuid.uuid4().hex[:8].upper()}",
        "raw": FULL_MESSAGE if link else buildMessage(),
        "message_type": "ORU^R01",
        "result_status": "F",
        "pseudonym_code": "PSN-7K3Q-2M",
        "pseudonym_name": "Amber Falcon",
        "accession": "EXP-4H8D2K",
        "manifest_url": link,
        # as the parser always stores it (app_receiver/hl7.py)
        "clinical_info": {
            "indication": "Synthetic indication",
            "history": "",
            "risk_factors": ["Hypertension"],
        },
        "received_at": timezone.now() + timedelta(seconds=next(RECEIVED_ORDER)),
    }
    values.update(fields)
    return ReceiverMessage.objects.create(**values)


def listUrl():
    return reverse("app_receiver:v1:admin-messages")


def detailUrl(pk):
    return reverse("app_receiver:v1:admin-message-detail", kwargs={"pk": pk})


def manifestUrl(pk):
    return reverse("app_receiver:v1:admin-message-manifest", kwargs={"pk": pk})


def imageUrl(pk, n):
    return reverse("app_receiver:v1:admin-message-instance", kwargs={"pk": pk, "n": n})


def postInbox(client, body, key=KEY, content_type="application/hl7-v2"):
    headers = {"HTTP_X_RECEIVER_KEY": key} if key is not None else {}
    return client.generic(
        "POST",
        reverse("app_receiver:v1:hl7-inbox"),
        body,
        content_type=content_type,
        **headers,
    )


# ------------------ inbox ------------------


@pytest.mark.django_db
class TestInbox:
    # BT6.330
    def test_stores_the_message_with_its_link_and_acks(self, api_client):
        resp = postInbox(api_client, FULL_MESSAGE)

        assert resp.status_code == 200
        assert f"MSA|AA|{CONTROL_ID}" in resp.content.decode()
        message = ReceiverMessage.objects.get()
        assert message.control_id == CONTROL_ID and message.manifest_url == LINK
        row = AuditLog.objects.get(action="receiver.message_received")
        assert row.changes["has_images"] is True
        assert TOKEN not in json.dumps(row.changes) + row.target_repr

    # BT6.331
    def test_message_without_an_image_link_has_no_images(self, api_client):
        postInbox(api_client, buildMessage())

        assert ReceiverMessage.objects.get().manifest_url is None
        row = AuditLog.objects.get(action="receiver.message_received")
        assert row.changes["has_images"] is False

    # BT6.332
    def test_duplicate_control_id_is_acked_without_a_new_row(self, api_client):
        postInbox(api_client, FULL_MESSAGE)
        resp = postInbox(api_client, FULL_MESSAGE)

        assert resp.status_code == 200 and ReceiverMessage.objects.count() == 1
        assert AuditLog.objects.filter(action="receiver.message_received").count() == 1

    # BT6.368
    def test_a_resent_message_with_a_new_control_id_is_stored_again(self, api_client):
        second = FULL_MESSAGE.replace(CONTROL_ID, "VP-RESEND01")
        postInbox(api_client, FULL_MESSAGE)

        resp = postInbox(api_client, second)

        assert resp.status_code == 200
        assert "MSA|AA|VP-RESEND01" in resp.content.decode()
        rows = ReceiverMessage.objects.all()
        assert rows.count() == 2
        assert {r.accession for r in rows} == {"EXP-4H8D2K"}
        assert {r.control_id for r in rows} == {CONTROL_ID, "VP-RESEND01"}

    # BT6.333
    @pytest.mark.parametrize(
        "key", [None, "", "wrong", "k" * 31, "k" * 33, KEY.upper()]
    )
    def test_wrong_or_missing_key_is_401_and_stores_nothing(self, api_client, key):
        resp = postInbox(api_client, FULL_MESSAGE, key=key)

        assertError(resp, 401, "receiver_key_invalid")
        assert ReceiverMessage.objects.count() == 0

    # BT6.334
    def test_unset_server_key_rejects_everything(self, api_client, settings):
        settings.RECEIVER_INBOX_API_KEY = ""

        assert postInbox(api_client, FULL_MESSAGE, key="").status_code == 401
        assert postInbox(api_client, FULL_MESSAGE, key=KEY).status_code == 401

    # BT6.335
    @pytest.mark.parametrize(
        "content_type", ["application/json", "text/html", "image/png"]
    )
    def test_content_type_confusion_is_415(self, api_client, content_type):
        resp = postInbox(api_client, FULL_MESSAGE, content_type=content_type)

        assertError(resp, 415, "unsupported_media_type")
        assert ReceiverMessage.objects.count() == 0

    # BT6.336
    def test_oversized_body_is_413(self, api_client):
        resp = postInbox(api_client, "A" * (1024 * 1024 + 1), content_type="text/plain")

        assertError(resp, 413, "message_too_large")
        assert ReceiverMessage.objects.count() == 0

    # BT6.337
    @pytest.mark.parametrize("body", ["", "not hl7", "MSH|", "<html>x</html>"])
    def test_unparseable_message_is_400_with_a_reject_ack(self, api_client, body):
        resp = postInbox(api_client, body)

        assert resp.status_code == 400 and "MSA|AR" in resp.content.decode()
        assert ReceiverMessage.objects.count() == 0

    # BT6.338
    def test_non_utf8_body_is_400_not_500(self, api_client):
        resp = postInbox(api_client, b"\xff\xfe\x00MSH|", content_type="text/plain")

        assert resp.status_code == 400

    # BT6.339
    def test_a_login_cannot_replace_the_key(self, radiologist):
        assert postInbox(radiologist[1], FULL_MESSAGE, key=None).status_code == 401


# ------------------ list / detail ------------------


@pytest.mark.django_db
class TestListAndDetail:
    # BT6.340
    def test_list_shape_has_images_and_newest_first(self, radiologist):
        old = makeMessage(link=None)
        new = makeMessage()

        rows = assertPaginated(radiologist[1].get(listUrl()))

        assert [r["id"] for r in rows] == [str(new.pk), str(old.pk)]
        assert all(set(r) == LIST_KEYS for r in rows)
        assert [r["has_images"] for r in rows] == [True, False]

    # BT6.341
    def test_list_never_returns_the_link_or_token(self, radiologist):
        makeMessage()

        text = radiologist[1].get(listUrl()).content.decode()

        assert TOKEN not in text
        assert "manifest_url" not in text and "raw" not in text

    # BT6.342
    def test_list_is_paginated(self, radiologist):
        for _ in range(3):
            makeMessage()

        body = radiologist[1].get(listUrl(), {"page_size": 2}).json()

        assert body["count"] == 3 and len(body["results"]) == 2 and body["next"]

    # BT6.343
    def test_list_is_not_audited_and_not_cacheable(self, radiologist):
        makeMessage()

        resp = radiologist[1].get(listUrl())

        assert not AuditLog.objects.filter(action="receiver.message_view").exists()
        assert "no-store" in resp["Cache-Control"]

    # BT6.344
    def test_detail_shape_and_raw_masks_the_share_token(self, radiologist):
        message = makeMessage()

        data = assertSuccess(radiologist[1].get(detailUrl(message.pk)))

        assert set(data) == DETAIL_KEYS and data["has_images"] is True
        assert TOKEN not in json.dumps(data)
        assert BASE + "[token]" in data["raw"]
        assert data["raw"].count("\n") >= 3  # one segment per line

    # BT6.345
    def test_detail_without_an_image_link(self, radiologist):
        message = makeMessage(link=None)

        data = assertSuccess(radiologist[1].get(detailUrl(message.pk)))

        assert data["has_images"] is False and "manifest_url" not in data

    # BT6.346
    def test_detail_is_audited_once_without_the_token(self, radiologist):
        message = makeMessage()

        radiologist[1].get(detailUrl(message.pk))

        (row,) = AuditLog.objects.filter(action="receiver.message_view")
        assert row.actor == radiologist[0] and row.category == "read"
        assert TOKEN not in f"{row.changes} {row.target_repr}"

    # BT6.347
    def test_unknown_and_malformed_ids_are_404(self, radiologist):
        assertError(radiologist[1].get(detailUrl(uuid.uuid4())), 404, "not_found")
        for bad in ("abc", "1", "..%2fx"):
            resp = radiologist[1].get(f"/receiver/v1/admin/messages/{bad}")
            assert resp.status_code == 404
        assert not AuditLog.objects.filter(action="receiver.message_view").exists()

    # BT6.348
    def test_a_token_in_any_raw_segment_is_masked(self, radiologist):
        other = "OTHERtoken_" + "z" * 30
        message = makeMessage(
            raw=f"{FULL_MESSAGE}\rNTE|1||see {BASE}{other}/instances/2"
        )

        data = assertSuccess(radiologist[1].get(detailUrl(message.pk)))

        assert other not in data["raw"] and TOKEN not in data["raw"]

    # BT6.349
    def test_html_in_message_fields_is_returned_as_inert_json_text(self, radiologist):
        message = makeMessage(pseudonym_name="<script>alert(1)</script>")

        resp = radiologist[1].get(detailUrl(message.pk))

        assert resp["Content-Type"].startswith("application/json")
        assert assertSuccess(resp)["pseudonym_name"] == "<script>alert(1)</script>"


# ------------------ manifest through the link ------------------


@pytest.mark.django_db
class TestManifest:
    # BT6.350
    def test_returns_the_whitelisted_manifest_without_urls_or_token(self, radiologist):
        message = makeMessage()

        with mock.patch(FETCH, return_value=CLEAN_MANIFEST) as fetch:
            data = assertSuccess(radiologist[1].get(manifestUrl(message.pk)))

        fetch.assert_called_once_with(LINK, "manifest")
        assert data["image_count"] == 2 and data["series"][0]["instances"][0]["n"] == 1
        assert TOKEN not in json.dumps(data) and "url" not in json.dumps(data)

    # BT6.351
    def test_no_link_and_unknown_message_are_404_without_a_fetch(self, radiologist):
        message = makeMessage(link=None)

        with mock.patch(FETCH) as fetch:
            assertError(radiologist[1].get(manifestUrl(message.pk)), 404, "not_found")
            assertError(radiologist[1].get(manifestUrl(uuid.uuid4())), 404, "not_found")

        fetch.assert_not_called()

    # BT6.352
    def test_expired_link_is_410_link_expired(self, radiologist):
        message = makeMessage()

        with mock.patch(FETCH, side_effect=FetchError("link_expired")):
            resp = radiologist[1].get(manifestUrl(message.pk))

        assertError(resp, 410, "link_expired")

    # BT6.353
    @pytest.mark.parametrize(
        "code",
        [
            "connection_error",
            "timeout",
            "http_5xx",
            "invalid_json",
            "bad_content_type",
            "too_large",
            "url_not_allowed",
            "redirect_blocked",
            "http_4xx",
        ],
    )
    def test_any_other_fetch_failure_is_502_without_detail(self, radiologist, code):
        message = makeMessage()

        with mock.patch(FETCH, side_effect=FetchError(code, transient=True)):
            resp = radiologist[1].get(manifestUrl(message.pk))

        assertError(resp, 502, "link_fetch_failed")
        assert code not in resp.content.decode() and TOKEN not in resp.content.decode()

    # BT6.354
    def test_failures_do_not_log_the_link_or_token(self, radiologist, caplog):
        message = makeMessage()

        with mock.patch(FETCH, side_effect=FetchError("connection_error")):
            radiologist[1].get(manifestUrl(message.pk))

        assert TOKEN not in caplog.text and LINK not in caplog.text

    # BT6.355
    @pytest.mark.parametrize(
        "link",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://evil.test:8000/exchange/v1/shared/" + TOKEN,
            "http://127.0.0.1:8000/exchange/v1/shared/../admin/" + TOKEN,
            "file:///etc/passwd",
            "gopher://127.0.0.1:8000/x",
            BASE + TOKEN + "?next=http://evil.test",
            "http://127.0.0.1:8000@evil.test/exchange/v1/shared/" + TOKEN,
        ],
    )
    def test_ssrf_guard_blocks_a_link_outside_the_allowed_base(self, radiologist, link):
        message = makeMessage(link=link)

        with mock.patch("app_receiver.utils.requests.Session") as session:
            manifest = radiologist[1].get(manifestUrl(message.pk))
            image = radiologist[1].get(imageUrl(message.pk, 1))

        assertError(manifest, 502, "link_fetch_failed")
        assertError(image, 502, "link_fetch_failed")
        session.assert_not_called()  # nothing was ever requested

    # BT6.356
    @pytest.mark.parametrize(
        "role, expected",
        [
            ("Radiologist", 200),
            ("Admin", 200),
            ("Technologist", 403),
            ("Front desk", 403),
        ],
    )
    def test_role_matrix_on_every_endpoint(self, role, expected):
        message = makeMessage()
        _, client = makeUser(role)

        with mock.patch(FETCH, return_value=CLEAN_MANIFEST):
            statuses = {
                "list": client.get(listUrl()).status_code,
                "detail": client.get(detailUrl(message.pk)).status_code,
                "manifest": client.get(manifestUrl(message.pk)).status_code,
            }
        with mock.patch(FETCH, return_value=DICOM):
            statuses["image"] = client.get(imageUrl(message.pk, 1)).status_code

        assert set(statuses.values()) == {expected}, statuses

    # BT6.357
    def test_anonymous_and_bad_token_are_401_on_every_endpoint(self, api_client):
        message = makeMessage()
        urls = [
            listUrl(),
            detailUrl(message.pk),
            manifestUrl(message.pk),
            imageUrl(message.pk, 1),
        ]

        with mock.patch(FETCH) as fetch:
            for url in urls:
                assert api_client.get(url).status_code == 401, url
            api_client.credentials(HTTP_AUTHORIZATION="Bearer not.a.token")
            for url in urls:
                assert api_client.get(url).status_code == 401, url

        fetch.assert_not_called()

    # BT6.358
    @pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
    def test_write_methods_are_405(self, radiologist, method):
        message = makeMessage()

        for url in (
            detailUrl(message.pk),
            manifestUrl(message.pk),
            imageUrl(message.pk, 1),
        ):
            assert getattr(radiologist[1], method)(url).status_code == 405


# ------------------ one image through the link ------------------


@pytest.mark.django_db
class TestInstance:
    # BT6.360
    def test_passes_on_the_dicom_with_safe_headers(self, radiologist):
        message = makeMessage()

        with mock.patch(FETCH, return_value=DICOM) as fetch:
            resp = radiologist[1].get(imageUrl(message.pk, 2))

        assert resp.status_code == 200 and resp.content == DICOM
        assert resp["Content-Type"] == "application/dicom"
        assert resp["X-Content-Type-Options"] == "nosniff"
        assert "no-store" in resp["Cache-Control"]
        fetch.assert_called_once_with(LINK + "/instances/2", "instance")

    # BT6.361
    def test_no_link_is_404(self, radiologist):
        message = makeMessage(link=None)

        assertError(radiologist[1].get(imageUrl(message.pk, 1)), 404, "not_found")

    # BT6.362
    def test_expired_and_failing_link(self, radiologist):
        message = makeMessage()

        with mock.patch(FETCH, side_effect=FetchError("link_expired")):
            resp = radiologist[1].get(imageUrl(message.pk, 1))
        assertError(resp, 410, "link_expired")
        with mock.patch(FETCH, side_effect=FetchError("http_5xx", transient=True)):
            resp = radiologist[1].get(imageUrl(message.pk, 1))
        assertError(resp, 502, "link_fetch_failed")

    # BT6.363
    @pytest.mark.parametrize("n", [0, 1000000, 10**12])
    def test_out_of_range_image_numbers_never_reach_the_network(self, radiologist, n):
        message = makeMessage()

        with mock.patch("app_receiver.utils.requests.Session") as session:
            resp = radiologist[1].get(imageUrl(message.pk, n))

        assertError(resp, 502, "link_fetch_failed")  # the URL guard allows 1..999999
        session.assert_not_called()

    # BT6.364
    @pytest.mark.parametrize("bad", ["-1", "1.5", "abc", "1/../2", "%2e%2e", "1%00"])
    def test_malformed_image_numbers_are_404(self, radiologist, bad):
        message = makeMessage()
        url = f"/receiver/v1/admin/messages/{message.pk}/instances/{bad}"

        with mock.patch(FETCH) as fetch:
            resp = radiologist[1].get(url)

        assert resp.status_code == 404
        fetch.assert_not_called()

    # BT6.365
    def test_dicom_accept_header_does_not_cause_406(self, radiologist):
        message = makeMessage()

        with mock.patch(FETCH, return_value=DICOM):
            resp = radiologist[1].get(
                imageUrl(message.pk, 1), HTTP_ACCEPT="application/dicom"
            )

        assert resp.status_code == 200

    # BT6.366
    def test_a_message_only_reads_its_own_link(self, radiologist):
        makeMessage(link=BASE + "A" * 40)
        second = makeMessage(link=BASE + "B" * 40)

        with mock.patch(FETCH, return_value=DICOM) as fetch:
            radiologist[1].get(imageUrl(second.pk, 1))

        fetch.assert_called_once_with(BASE + "B" * 40 + "/instances/1", "instance")

    # BT6.367
    def test_the_image_endpoint_stores_nothing(self, radiologist):
        message = makeMessage()
        before = ReceiverMessage.objects.filter(pk=message.pk).values().get()

        with mock.patch(FETCH, return_value=DICOM):
            radiologist[1].get(imageUrl(message.pk, 1))

        assert ReceiverMessage.objects.filter(pk=message.pk).values().get() == before
