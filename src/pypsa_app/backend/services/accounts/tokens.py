"""Token helpers shared by sign-up, password reset and the email job."""

import hashlib
from datetime import timedelta

from pypsa_app.backend.settings import settings

VERIFICATION_TTL = timedelta(hours=24)
PASSWORD_RESET_TTL = timedelta(hours=1)


def digest(token: str) -> str:
    """Return the sha256 hex of a token, the only form stored."""
    return hashlib.sha256(token.encode()).hexdigest()


def verification_link(token: str) -> str:
    return f"{settings.public_base_url}/verify?token={token}"


def password_reset_link(token: str) -> str:
    """Return the reset page's URL with the token in the fragment.

    The token alone takes over an account, and a fragment reaches no access log.
    """
    return f"{settings.public_base_url}/reset-password#token={token}"
