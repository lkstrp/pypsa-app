"""Unit tests for the SMTP notification service.

Every test mocks smtplib.SMTP so nothing touches the network. The message is
inspected as the EmailMessage handed to send_message.
"""

import re
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from html import unescape
from smtplib import SMTPAuthenticationError, SMTPServerDisconnected
from unittest.mock import ANY, MagicMock

import pytest

import pypsa_app.backend.services.accounts.email as email_module
from tests.support.settings import settings_override


@pytest.fixture
def smtp_config() -> None:
    """Enable SMTP with a plain host so the SMTP (non-SSL) path is taken."""
    settings_override(
        mode="server",
        auth={
            "smtp_host": "smtp.test",
            "smtp_port": 587,
            "smtp_username": None,
            "smtp_password": None,
            "smtp_use_tls": False,
            "smtp_from_address": "noreply@test.local",
        },
        app={"base_url": "http://app.test"},
    )


# The footer links to the app as well, so a test names the button's own tag.
SIGN_IN_BUTTON = '<a href="http://app.test" target="_blank"'


def _sent_message(smtp_cls: MagicMock) -> EmailMessage:
    """The EmailMessage passed to send_message on the mocked server."""
    server = smtp_cls.return_value
    server.send_message.assert_called_once()
    return server.send_message.call_args.args[0]


def test_send_builds_and_sends_message(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    email_module.send("alice@example.com", email_module.render_account_approved())

    smtp_cls.assert_called_once_with("smtp.test", 587, timeout=10)
    msg = _sent_message(smtp_cls)
    assert msg["To"] == "alice@example.com"
    assert msg["Subject"] == "Your account has been approved"
    assert "noreply@test.local" in msg["From"]
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "has been approved" in html
    assert "Sign in" in html
    assert SIGN_IN_BUTTON in html


def test_logo_is_an_inline_png_the_html_references(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    email_module.send("alice@example.com", email_module.render_account_approved())

    msg = _sent_message(smtp_cls)
    images = [part for part in msg.walk() if part.get_content_maintype() == "image"]
    assert len(images) == 1
    logo = images[0]
    assert logo.get_content_type() == "image/png"
    assert logo.get_content_disposition() == "inline"
    assert logo.get_content().startswith(b"\x89PNG\r\n\x1a\n")

    html = msg.get_body(preferencelist=("html",)).get_content()
    content_id = logo["Content-ID"].removeprefix("<").removesuffix(">")
    assert re.findall(r'<img src="([^"]*)"', html) == [f"cid:{content_id}"]
    text = msg.get_body(preferencelist=("plain",)).get_content()
    assert text.startswith("Your PyPSA App account has been approved.")


def test_ssl_port_uses_smtp_ssl(monkeypatch: pytest.MonkeyPatch) -> None:
    settings_override(
        mode="server",
        auth={
            "smtp_host": "smtp.test",
            "smtp_port": 465,
            "smtp_username": None,
            "smtp_password": None,
        },
        app={"base_url": "http://app.test"},
    )
    ssl_cls = MagicMock()
    plain_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP_SSL", ssl_cls)
    monkeypatch.setattr(email_module.smtplib, "SMTP", plain_cls)

    email_module.send("a@example.com", email_module.render_account_approved())

    ssl_cls.assert_called_once_with("smtp.test", 465, timeout=10, context=ANY)
    plain_cls.assert_not_called()


@pytest.mark.parametrize("port", [465, 587])
def test_tls_connection_verifies_server_certificate(
    monkeypatch: pytest.MonkeyPatch, port: int
) -> None:
    settings_override(
        mode="server",
        auth={"smtp_host": "smtp.test", "smtp_port": port, "smtp_use_tls": True},
        app={"base_url": "http://app.test"},
    )
    ssl_cls = MagicMock()
    plain_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP_SSL", ssl_cls)
    monkeypatch.setattr(email_module.smtplib, "SMTP", plain_cls)

    email_module.send("a@example.com", email_module.render_account_approved())

    call = (
        ssl_cls.call_args if port == 465 else plain_cls.return_value.starttls.call_args
    )
    context = call.kwargs["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_login_used_when_credentials_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_override(
        mode="server",
        auth={
            "smtp_host": "smtp.test",
            "smtp_port": 587,
            "smtp_use_tls": True,
            "smtp_username": "user",
            "smtp_password": "secret",
        },
        app={"base_url": "http://app.test"},
    )
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    email_module.send("a@example.com", email_module.render_account_approved())

    server = smtp_cls.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("user", "secret")


def test_send_with_smtp_off_raises_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_override(mode="server", auth={"smtp_host": None})
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    with pytest.raises(email_module.EmailNotConfiguredError):
        email_module.send("a@example.com", email_module.render_account_approved())

    smtp_cls.assert_not_called()


# --- renders ---------------------------------------------------------------


VERIFY_LINK = "http://app.test/verify?token=abc123&next=home"
RESET_LINK = "http://app.test/reset-password#token=abc123"


def test_render_verification_asks_for_the_sign_up_password(smtp_config: None) -> None:
    mail = email_module.render_verification(VERIFY_LINK)

    assert (
        "Someone signed up for PyPSA App with this address. Open the link and "
        "enter the password chosen at sign-up to finish. The link is valid for "
        "24 hours. If this was not you, ignore this email."
    ) in mail.text


@pytest.mark.parametrize(
    ("render", "subject", "action_label", "action_url"),
    [
        pytest.param(
            email_module.render_account_approved,
            "Your account has been approved",
            "Sign in",
            "http://app.test",
            id="approved",
        ),
        pytest.param(
            lambda: email_module.render_new_user_pending("alice"),
            "New user pending approval",
            "Review user",
            "http://app.test/admin/users",
            id="pending",
        ),
        pytest.param(
            lambda: email_module.render_verification(VERIFY_LINK),
            "Verify your email address",
            "Verify email",
            VERIFY_LINK,
            id="verification",
        ),
        pytest.param(
            lambda: email_module.render_signup_attempt("o'hara@example.com"),
            "Sign-up attempt for your account",
            "Sign in",
            "http://app.test/login",
            id="signup-attempt",
        ),
        pytest.param(
            lambda: email_module.render_password_reset(RESET_LINK),
            "Choose a new password",
            "Choose a new password",
            RESET_LINK,
            id="password-reset",
        ),
    ],
)
def test_html_and_text_carry_the_same_paragraphs_and_link(
    smtp_config: None,
    render: Callable[[], email_module.RenderedEmail],
    subject: str,
    action_label: str,
    action_url: str,
) -> None:
    mail = render()

    assert mail.subject == subject
    *paragraphs, action = mail.text.split("\n\n")
    assert paragraphs
    assert [unescape(p) for p in re.findall(r"<p>(.*?)</p>", mail.html)] == paragraphs
    assert action == f"{action_label}:\n{action_url}\n"
    button = re.search(
        r'<a href="([^"]*)" target="_blank"[^>]*>(.*?)</a>', mail.html, re.DOTALL
    )
    assert button is not None
    assert unescape(button[1]) == action_url
    assert button[2].strip() == action_label


def test_markup_in_a_username_shows_as_text(smtp_config: None) -> None:
    mail = email_module.render_new_user_pending("<b>alice</b>")

    assert "&lt;b&gt;alice&lt;/b&gt;" in mail.html
    assert "<b>" not in mail.html
    assert "<b>alice</b>" in mail.text


# --- error contract -------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        SMTPAuthenticationError(535, b"bad creds"),
        SMTPServerDisconnected("gone"),
        OSError("connection reset"),
    ],
)
def test_send_errors_propagate_after_one_connect(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    smtp_cls = MagicMock()
    smtp_cls.return_value.send_message.side_effect = error
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    with pytest.raises(type(error)):
        email_module.send("a@example.com", email_module.render_account_approved())

    assert smtp_cls.call_count == 1


def test_scrub_error_hides_credentials() -> None:
    settings_override(
        mode="server",
        auth={
            "smtp_host": "smtp.test",
            "smtp_username": "mailuser",
            "smtp_password": "hunter2pw",
        },
    )
    exc = SMTPAuthenticationError(535, b"login mailuser/hunter2pw rejected")

    text = email_module.scrub_error(exc)

    assert "hunter2pw" not in text
    assert "mailuser" not in text
    assert text.startswith("SMTPAuthenticationError: ")
    assert "***" in text


def test_scrub_error_truncates_to_500_chars() -> None:
    assert len(email_module.scrub_error(OSError("x" * 2000))) == 500
