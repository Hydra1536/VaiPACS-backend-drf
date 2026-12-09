from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail

from services.email_auth_services import (
    sendOTPLoginEmail,
    sendPasswordResetTokenEmail,
)

EMAIL_TEMPLATES = Path(settings.BASE_DIR) / "templates" / "emails"
CONTEXT = {
    "first_name": "Ada",
    "otp": "123456",
    "expire_time": 5,
}

SENDERS = [
    (sendOTPLoginEmail, "emails/otp_login.html"),
    (sendPasswordResetTokenEmail, "emails/reset_pass.html"),
]


def test_every_template_has_a_sender():
    templates = {f"emails/{path.name}" for path in EMAIL_TEMPLATES.glob("*.html")}
    assert templates == {template for _, template in SENDERS}


@pytest.mark.parametrize("send,template", SENDERS)
def test_emails_use_the_project_name(settings, send, template):
    settings.PROJECT_GIVEN_NAME = "Acme Test"
    send("Subject", template, CONTEXT, ["to@example.com"])

    html = mail.outbox[-1].alternatives[0][0]
    assert "Thank you for choosing Acme Test." in html
    assert "vairad" not in html.lower()  # no hard-coded brand
