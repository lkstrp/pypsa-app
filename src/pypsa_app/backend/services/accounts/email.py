"""Email notification service using SMTP."""

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import NamedTuple

from jinja2 import Environment, FileSystemLoader
from markupsafe import escape

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_SHORT_VERSION = re.sub(r"\.post\d+\.", ".", __version__).split("+")[0]

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=True,
)


def _render_html(
    subject: str,
    content: str,
    app_url: str,
    action_url: str | None = None,
    action_label: str | None = None,
) -> str:
    """Render the base email template with the given context."""
    template = _jinja_env.get_template("email.html.j2")
    return template.render(
        subject=subject,
        content=content,
        app_url=app_url,
        version=_SHORT_VERSION,
        action_url=action_url,
        action_label=action_label,
    )


def _build_message(
    to: str,
    subject: str,
    body_html: str,
    body_text: str,
) -> EmailMessage:
    """Build a multipart email message with text and HTML alternatives."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"PyPSA App <{settings.auth.smtp_from_address}>"
    msg["To"] = to
    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")
    return msg


def _smtp_send(msg: EmailMessage) -> None:
    """Open an SMTP connection and send a message."""
    host = settings.auth.smtp_host
    if host is None:
        # send() already gates on smtp_enabled, which requires a host.
        msg_text = "SMTP host is not configured"
        raise RuntimeError(msg_text)
    # Built per send so that each one reads SSL_CERT_FILE.
    context = ssl.create_default_context()
    server: smtplib.SMTP
    if settings.auth.smtp_port == 465:  # noqa: PLR2004
        server = smtplib.SMTP_SSL(
            host, settings.auth.smtp_port, timeout=10, context=context
        )
    else:
        server = smtplib.SMTP(host, settings.auth.smtp_port, timeout=10)

    with server:
        if settings.auth.smtp_port != 465 and settings.auth.smtp_use_tls:  # noqa: PLR2004
            server.starttls(context=context)
        if settings.auth.smtp_username and settings.auth.smtp_password:
            server.login(settings.auth.smtp_username, settings.auth.smtp_password)
        server.send_message(msg)


class EmailNotConfiguredError(RuntimeError):
    """Raised by send() when SMTP is switched off."""


class RenderedEmail(NamedTuple):
    """A rendered message: subject plus HTML and plain-text bodies."""

    subject: str
    html: str
    text: str


def _render(
    subject: str,
    content: str,
    body_text: str,
    action_url: str | None = None,
    action_label: str | None = None,
) -> RenderedEmail:
    html = _render_html(
        subject=subject,
        content=content,
        app_url=settings.public_base_url,
        action_url=action_url,
        action_label=action_label,
    )
    return RenderedEmail(subject, html, body_text)


def send(to: str, mail: RenderedEmail) -> None:
    """Send one message with a single SMTP attempt.

    Every failure propagates, and retrying is the caller's job.
    """
    if not settings.smtp_enabled:
        msg_text = "SMTP is not configured"
        raise EmailNotConfiguredError(msg_text)
    _smtp_send(_build_message(to, mail.subject, mail.html, mail.text))
    logger.info("Email sent to %s: %s", to, mail.subject)


def scrub_error(exc: BaseException) -> str:
    """Describe an exception for storage, without SMTP credentials, in 500 chars."""
    text = f"{type(exc).__name__}: {exc}"
    for secret in (settings.auth.smtp_password, settings.auth.smtp_username):
        if secret:
            text = text.replace(str(secret), "***")
    return text[:500]


def render_account_approved(username: str) -> RenderedEmail:
    """Render the account-approved notification."""
    safe_name = escape(username)
    return _render(
        subject="Your account has been approved",
        content=(
            f"<p>Hi {safe_name},</p>"
            f"<p>Your PyPSA App account has been approved. "
            f"You can now sign in and start using the application.</p>"
        ),
        body_text=(
            f"Hi {username},\n\n"
            f"Your PyPSA App account has been approved. "
            f"You can now sign in and start using the application.\n\n"
            f"Sign in at: {settings.public_base_url}\n\n"
        ),
        action_url=settings.public_base_url,
        action_label="Sign in",
    )


def render_new_user_pending(username: str) -> RenderedEmail:
    """Render the admin notice of a signup awaiting approval."""
    safe_name = escape(username)
    admin_url = f"{settings.public_base_url}/admin/users"
    return _render(
        subject="New user pending approval",
        content=(
            f"<p>A new user <strong>{safe_name}</strong> has signed up "
            f"and is waiting for approval.</p>"
            f"<p>Please review their account in the admin panel.</p>"
        ),
        body_text=(
            f"A new user '{username}' has signed up and is "
            f"waiting for approval.\n\n"
            f"Review pending users at: {admin_url}\n\n"
        ),
        action_url=admin_url,
        action_label="Review user",
    )


def render_verification(username: str, link: str) -> RenderedEmail:
    """Render the signup verification link."""
    safe_name = escape(username)
    return _render(
        subject="Verify your email address",
        content=(
            f"<p>Hi {safe_name},</p>"
            f"<p>Please confirm your email address to finish creating your "
            f"PyPSA App account. The link is valid for 24 hours.</p>"
            f"<p>If you did not sign up, you can ignore this email.</p>"
        ),
        body_text=(
            f"Hi {username},\n\n"
            f"Please confirm your email address to finish creating your "
            f"PyPSA App account. The link is valid for 24 hours.\n\n"
            f"Verify your email at: {link}\n\n"
            f"If you did not sign up, you can ignore this email.\n\n"
        ),
        action_url=link,
        action_label="Verify email",
    )


def render_signup_attempt(email: str) -> RenderedEmail:
    """Render the notice that someone tried to sign up with an existing address."""
    safe_email = escape(email)
    login_url = f"{settings.public_base_url}/login"
    return _render(
        subject="Sign-up attempt for your account",
        content=(
            f"<p>Someone tried to sign up for PyPSA App with {safe_email}, "
            f"but an account with this address already exists.</p>"
            f"<p>If this was you, you can sign in instead. "
            f"Otherwise, you can ignore this email.</p>"
        ),
        body_text=(
            f"Someone tried to sign up for PyPSA App with {email}, "
            f"but an account with this address already exists.\n\n"
            f"If this was you, sign in at: {login_url}\n"
            f"Otherwise, you can ignore this email.\n\n"
        ),
        action_url=login_url,
        action_label="Sign in",
    )
