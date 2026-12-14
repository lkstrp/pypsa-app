"""Salted id hashes and the default service name, for tracing and the feedback relay.

A leaf, so the feedback relay pseudonymizes without loading the agent package.
"""

import hashlib
import hmac
import uuid

from pypsa_app.backend.settings import settings

DEFAULT_SERVICE_NAME = "pypsa-app"


def hash_id(value: uuid.UUID) -> str:
    """Keyed hash of an id: HMAC-SHA256 under the instance salt, 32 hex chars."""
    salt = settings.telemetry_salt
    if salt is None or not salt.get_secret_value():
        msg = "hash_id needs TELEMETRY_SALT"
        raise RuntimeError(msg)
    key = salt.get_secret_value().encode()
    return hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:32]
