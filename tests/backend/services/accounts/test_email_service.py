"""Unit tests for the SMTP notification service.

Every test mocks smtplib.SMTP so nothing touches the network. The message is
inspected as the EmailMessage handed to send_message.
"""

import ssl
from email.message import EmailMessage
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

    email_module.send(
        "alice@example.com", email_module.render_account_approved("alice")
    )

    smtp_cls.assert_called_once_with("smtp.test", 587, timeout=10)
    msg = _sent_message(smtp_cls)
    assert msg["To"] == "alice@example.com"
    assert msg["Subject"] == "Your account has been approved"
    assert "noreply@test.local" in msg["From"]
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "alice" in html
    assert "Sign in" in html
    assert SIGN_IN_BUTTON in html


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

    email_module.send("a@example.com", email_module.render_account_approved("alice"))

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

    email_module.send("a@example.com", email_module.render_account_approved("alice"))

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

    email_module.send("a@example.com", email_module.render_account_approved("alice"))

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
        email_module.send(
            "a@example.com", email_module.render_account_approved("alice")
        )

    smtp_cls.assert_not_called()


# --- renders ---------------------------------------------------------------


def test_render_verification_carries_link_in_html_and_text(smtp_config: None) -> None:
    link = "http://app.test/verify?token=abc123"

    mail = email_module.render_verification("<b>alice</b>", link)

    assert mail.subject == "Verify your email address"
    assert link in mail.html
    assert link in mail.text
    assert "Verify email" in mail.html
    assert "24 hours" in mail.text
    assert "<b>alice</b>" not in mail.html


def test_render_signup_attempt_links_to_login(smtp_config: None) -> None:
    mail = email_module.render_signup_attempt("alice@example.com")

    assert mail.subject == "Sign-up attempt for your account"
    assert "alice@example.com" in mail.html
    assert "already exists" in mail.text
    assert "ignore" in mail.text
    assert "http://app.test/login" in mail.html


def test_render_new_user_pending_links_to_admin_users(smtp_config: None) -> None:
    mail = email_module.render_new_user_pending("bob")

    assert mail.subject == "New user pending approval"
    assert "bob" in mail.html
    assert "bob" in mail.text
    assert "http://app.test/admin/users" in mail.html
    assert "http://app.test/admin/users" in mail.text


def test_render_account_approved_links_to_app(smtp_config: None) -> None:
    mail = email_module.render_account_approved("alice")

    assert mail.subject == "Your account has been approved"
    assert SIGN_IN_BUTTON in mail.html
    assert "Sign in at: http://app.test\n" in mail.text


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
        email_module.send(
            "a@example.com", email_module.render_account_approved("alice")
        )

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
