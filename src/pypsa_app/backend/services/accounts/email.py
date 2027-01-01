"""Email notification service using SMTP."""

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import NamedTuple

from jinja2 import Environment, FileSystemLoader

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_SHORT_VERSION = re.sub(r"\.post\d+\.", ".", __version__).split("+")[0]

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=True,
)
_LOGO_CID = "logo@pypsa-app"


def _build_message(
    to: str,
    subject: str,
    body_html: str,
    body_text: str,
) -> EmailMessage:
    """Build a message with a text and an HTML version, the logo inline."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"PyPSA App <{settings.auth.smtp_from_address}>"
    msg["To"] = to
    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")
    _, html_part = msg.iter_parts()
    html_part.add_related(
        (_TEMPLATE_DIR / "logo.png").read_bytes(),
        maintype="image",
        subtype="png",
        cid=f"<{_LOGO_CID}>",
        filename="logo.png",
        disposition="inline",
    )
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
    subject: str, paragraphs: list[str], action_label: str, action_url: str
) -> RenderedEmail:
    """Render the HTML and the plain-text version of one mail."""
    html = _jinja_env.get_template("email.html.j2").render(
        subject=subject,
        paragraphs=paragraphs,
        action_label=action_label,
        action_url=action_url,
        app_url=settings.public_base_url,
        version=_SHORT_VERSION,
        logo_cid=_LOGO_CID,
    )
    text = "\n\n".join([*paragraphs, f"{action_label}:\n{action_url}\n"])
    return RenderedEmail(subject, html, text)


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


def render_account_approved() -> RenderedEmail:
    """Render the account-approved notification, without a name."""
    return _render(
        subject="Your account has been approved",
        paragraphs=[
            (
                "Your PyPSA App account has been approved. "
                "You can now sign in and start using the application."
            )
        ],
        action_label="Sign in",
        action_url=settings.public_base_url,
    )


def render_new_user_pending(username: str) -> RenderedEmail:
    """Render the admin notice of a signup awaiting approval."""
    return _render(
        subject="New user pending approval",
        paragraphs=[
            f"A new user {username} has signed up and is waiting for approval.",
            "Please review their account in the admin panel.",
        ],
        action_label="Review user",
        action_url=f"{settings.public_base_url}/admin/users",
    )


def render_verification(link: str) -> RenderedEmail:
    """Render the signup verification link, without a name."""
    return _render(
        subject="Verify your email address",
        paragraphs=[
            (
                "Someone signed up for PyPSA App with this address. Open the link and "
                "enter the password chosen at sign-up to finish. The link is valid for "
                "24 hours. If this was not you, ignore this email."
            )
        ],
        action_label="Verify email",
        action_url=link,
    )


def render_signup_attempt(email: str) -> RenderedEmail:
    """Render the notice that someone tried to sign up with an existing address."""
    return _render(
        subject="Sign-up attempt for your account",
        paragraphs=[
            (
                f"Someone tried to sign up for PyPSA App with {email}, "
                "but an account with this address already exists."
            ),
            (
                "If this was you, you can sign in instead. "
                "Otherwise, you can ignore this email."
            ),
        ],
        action_label="Sign in",
        action_url=f"{settings.public_base_url}/login",
    )


def render_password_reset(link: str) -> RenderedEmail:
    """Render the link to choose a new password, without a name."""
    return _render(
        subject="Choose a new password",
        paragraphs=[
            "Someone asked for a new PyPSA App password for this address.",
            (
                "The link is valid for one hour and works once. "
                "If this was not you, ignore this email. Your password stays the same."
            ),
        ],
        action_label="Choose a new password",
        action_url=link,
    )
