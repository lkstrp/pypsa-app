"""Verification token helpers shared by signup and the email job."""

import hashlib
from datetime import timedelta

from pypsa_app.backend.settings import settings

VERIFICATION_TTL = timedelta(hours=24)


def digest(token: str) -> str:
    """Return the sha256 hex of a token, the only form stored."""
    return hashlib.sha256(token.encode()).hexdigest()


def verification_link(token: str) -> str:
    return f"{settings.public_base_url}/verify?token={token}"
