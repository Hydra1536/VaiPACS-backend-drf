"""Every auth event writes the right audit row (docs/agents/security.md)."""

import pytest
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from app_audit import actions
from app_audit.models import AuditLog, AuditStatus
from app_audit.test_utils import assertAudited, assertNoSecretInAudit, assertNotAudited

PASSWORD = "Str0ng-pass-123"
FAILED = AuditStatus.FAILED

VIEWS = "app_auth.v1_api.views"
SENDERS = [
    f"{VIEWS}.auth_views.sendOTPLoginEmail.delay",
    f"{VIEWS}.auth_views.sendPasswordResetTokenEmail.delay",
]


def url(name):
    return reverse(f"app_auth:v1:{name}")


@pytest.fixture
def sent(monkeypatch):
    """Captures outgoing emails; .code() returns the last one-time code."""

    class Outbox(list):
        def code(self):
            return self[-1][1]["context"]["otp"]

    outbox = Outbox()
    for path in SENDERS:
        monkeypatch.setattr(path, lambda *a, **k: outbox.append((a, k)))
    return outbox


@pytest.fixture
def user(login_user):
    return login_user(password=PASSWORD)[0]


@pytest.fixture
def user_client(create_user_and_client_for_test_case):
    user, client, tokens = create_user_and_client_for_test_case(
        {"email": "me@example.com", "username": "me@example.com"}, password=PASSWORD
    )
    return user, client, tokens


# ------------------ password login ------------------


@pytest.mark.django_db
def test_login_success(api_client, user, settings):
    settings.MFA_ENABLE = False  # direct login; the MFA path is tested below
    api_client.post(url("login"), {"email": user.email, "password": PASSWORD})
    assertAudited(actions.USER_LOGIN, actor=user, changes={"method": "password"})
    assertNoSecretInAudit(PASSWORD)


@pytest.mark.django_db
def test_login_unknown_email_records_attempted_email(api_client):
    api_client.post(url("login"), {"email": "ghost@example.com", "password": "x"})
    assertAudited(
        actions.USER_LOGIN,
        FAILED,
        actor=None,
        actor_email="ghost@example.com",
        changes={"method": "password", "reason": "invalid_credentials"},
    )


@pytest.mark.django_db
def test_login_wrong_password_links_the_account(api_client, user):
    api_client.post(url("login"), {"email": user.email, "password": "wrong-pass"})
    assertAudited(
        actions.USER_LOGIN,
        FAILED,
        actor=user,
        changes={"method": "password", "reason": "invalid_credentials"},
    )
    assertNoSecretInAudit("wrong-pass")


@pytest.mark.django_db
def test_login_inactive(api_client, user):
    user.is_active = False
    user.save()
    api_client.post(url("login"), {"email": user.email, "password": PASSWORD})
    assertAudited(
        actions.USER_LOGIN,
        FAILED,
        actor=user,
        changes={"method": "password", "reason": "account_inactive"},
    )


# ------------------ MFA (emailed code) ------------------


@pytest.mark.django_db
def test_mfa_code_sent_then_verified(api_client, user, sent, settings):
    settings.MFA_ENABLE = True
    api_client.post(url("login"), {"email": user.email, "password": PASSWORD})
    assertAudited(
        actions.USER_LOGIN_OTP_SENT, actor=user, changes={"platform": "email"}
    )
    assertNotAudited(actions.USER_LOGIN)
    otp = sent.code()

    api_client.post(url("login-otp-verify"), {"email": user.email, "token": otp})
    assertAudited(actions.USER_LOGIN, actor=user, changes={"method": "otp"})
    assertNoSecretInAudit(otp, PASSWORD)


@pytest.mark.django_db
def test_otp_verify_failures(api_client, user, sent):
    api_client.post(
        url("login-otp-verify"), {"email": "ghost@example.com", "token": "1"}
    )
    api_client.post(url("login-otp-verify"), {"email": user.email, "token": "000000"})
    rows = AuditLog.objects.filter(action=actions.USER_LOGIN, status=FAILED)
    assert {
        (r.actor_email, r.changes["reason"], r.changes["method"]) for r in rows
    } == {
        ("ghost@example.com", "invalid_otp", "otp"),
        (user.email, "invalid_otp", "otp"),
    }


# ------------------ logout ------------------


@pytest.mark.django_db
def test_logout(user_client):
    user, client, tokens = user_client
    client.post(url("logout"), {"refresh_token": tokens["refresh"]})
    assertAudited(actions.USER_LOGOUT, actor=user)
    assertNoSecretInAudit(tokens["refresh"])


@pytest.mark.django_db
def test_refresh_tokens_not_audited(api_client, user):
    api_client.post(
        url("refresh-tokens"), {"refresh_token": str(RefreshToken.for_user(user))}
    )
    assert not AuditLog.objects.exists()


# ------------------ password reset / change ------------------


@pytest.mark.django_db
def test_password_reset_flow(api_client, user, sent):
    api_client.post(url("reset-password-token"), {"email": user.email})
    assertAudited(actions.USER_PASSWORD_RESET_REQUESTED, actor=user)
    otp = sent.code()

    api_client.post(
        url("reset-password"),
        {"email": user.email, "token": "000000", "password": "N3w-pass-456"},
    )
    assertAudited(
        actions.USER_PASSWORD_RESET,
        FAILED,
        actor=user,
        changes={"reason": "invalid_otp"},
    )

    api_client.post(
        url("reset-password"),
        {"email": user.email, "token": otp, "password": "N3w-pass-456"},
    )
    assertAudited(actions.USER_PASSWORD_RESET, actor=user)
    assertNoSecretInAudit(otp, "N3w-pass-456")


@pytest.mark.django_db
def test_password_reset_unknown_email(api_client, sent):
    api_client.post(url("reset-password-token"), {"email": "ghost@example.com"})
    assertAudited(
        actions.USER_PASSWORD_RESET_REQUESTED,
        FAILED,
        actor=None,
        actor_email="ghost@example.com",
        changes={"reason": "unknown_email"},
    )
    api_client.post(
        url("reset-password"),
        {"email": "ghost@example.com", "token": "1", "password": "x"},
    )
    assertAudited(actions.USER_PASSWORD_RESET, FAILED, actor_email="ghost@example.com")


@pytest.mark.django_db
def test_password_change(user_client):
    user, client, _ = user_client
    client.put(
        url("change-password"), {"old_password": "wrong", "password": "N3w-pass-456"}
    )
    assertAudited(
        actions.USER_PASSWORD_CHANGE,
        FAILED,
        actor=user,
        changes={"reason": "wrong_password"},
    )
    client.put(
        url("change-password"), {"old_password": PASSWORD, "password": "N3w-pass-456"}
    )
    assertAudited(actions.USER_PASSWORD_CHANGE, actor=user)
    assertNoSecretInAudit(PASSWORD, "N3w-pass-456")
