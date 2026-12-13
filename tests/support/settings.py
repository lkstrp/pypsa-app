"""Build and install test settings."""

import json
from typing import Any

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import Settings, install_overrides

# Dummy bucket, app URL and cross-site file host that server mode requires.
BUCKET_SETTINGS: dict[str, Any] = {
    "store_bucket_endpoint": "http://localhost:9000",
    "store_bucket_name": "store",
    "store_bucket_access_key_id": "testing",
    "store_bucket_secret_access_key": "testing",
    "base_url": "http://localhost:5173",
    "file_host_url": "https://usercontent.example.net",
    "file_host_keys": [
        {"kid": "k1", "secret": "test-file-host-secret-0123456789abcdef"}
    ],
}


def with_bucket(overrides: dict[str, object]) -> dict[str, object]:
    """`overrides` plus the dummy bucket and file host when they ask for server mode."""
    if overrides.get("mode") != "server":
        return overrides
    return {**BUCKET_SETTINGS, **overrides}


def settings_override(**overrides: object) -> Settings:
    """Install a Settings keeping the installed one's explicit fields plus the
    overrides."""
    return install_overrides(**with_bucket(overrides))


# The same coordinates as environment variables.
BUCKET_ENV: dict[str, str] = {
    k.upper(): v if isinstance(v, str) else json.dumps(v)
    for k, v in BUCKET_SETTINGS.items()
}


def drop_knowledge_from_base() -> None:
    """Let a stored `knowledge_dir` override apply over the test base.

    The autouse `_process_state` fixture reinstalls the test's settings after.
    """
    instance = settings_module.current()
    settings_module.install(
        Settings(
            **{
                name: getattr(instance, name)
                for name in instance.model_fields_set
                if name not in {"knowledge_dir", "default_model"}
            }
        )
    )
