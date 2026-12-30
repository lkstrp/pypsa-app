"""Build and install test settings."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import (
    Settings,
    env_var,
    explicit,
    install_overrides,
    nest,
)

if TYPE_CHECKING:
    import pytest

# Dummy bucket, app URL and cross-site file host that server mode requires.
BUCKET_SETTINGS: dict[str, Any] = {
    "app": {"base_url": "http://localhost:5173"},
    "store": {
        "bucket_endpoint": "http://localhost:9000",
        "bucket_name": "store",
        "bucket_access_key_id": "testing",
        "bucket_secret_access_key": "testing",
        "file_host_url": "https://usercontent.example.net",
        "file_host_keys": [
            {"kid": "k1", "secret": "test-file-host-secret-0123456789abcdef"}
        ],
    },
}

# A backends file that declares a backend, which turns runs on.
ONE_BACKEND = "backends:\n- {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"

# Kept out of `BUCKET_SETTINGS`, tests of the missing exec host rely on its absence.
EXEC_HOST_SETTINGS: dict[str, Any] = {
    "runs": {
        "exec_host_url": "http://exec-host:8000",
        "exec_host_secret": "s" * 16,
    },
}


def merged(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """The layers laid over each other, a domain's fields merged, later wins."""
    out: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            if isinstance(value, Mapping):
                out[key] = {**out.get(key, {}), **value}
            else:
                out[key] = value
    return out


def with_bucket(overrides: Mapping[str, Any]) -> dict[str, Any]:
    """`overrides` plus the dummy bucket and file host when they ask for server mode."""
    if overrides.get("mode") != "server":
        return dict(overrides)
    return merged(BUCKET_SETTINGS, overrides)


def settings_override(**overrides: object) -> Settings:
    """Install a Settings keeping the installed one's explicit fields plus the
    overrides, given as `mode=` and `<domain>={field: value}`."""
    return install_overrides(**with_bucket(overrides))


def data_dir_apart(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """An `app` override for tests that register folders under `tmp_path`.

    The harness puts the data folder at `tmp_path` itself, which refuses them all.
    """
    return {"data_dir": str(tmp_path_factory.mktemp("data"))}


def override_sign_up(*, open_signup: bool) -> None:
    """Install server settings with registration on, open or behind approval."""
    settings_override(
        mode="server",
        auth={"registration_enabled": True, "registration_approval": not open_signup},
        runs={**EXEC_HOST_SETTINGS["runs"], "exec_runtime": "microvm"},
    )


def _env_value(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


# The same coordinates as environment variables.
BUCKET_ENV: dict[str, str] = {
    env_var(f"{domain}.{field}"): _env_value(value)
    for domain, fields in BUCKET_SETTINGS.items()
    for field, value in fields.items()
}


def drop_from_base(*names: str) -> None:
    """Let stored overrides of the dotted fields apply over the test base.

    The autouse `_process_state` fixture reinstalls the test's settings after.
    """
    instance = settings_module.current()
    settings_module.install(
        Settings(
            **nest(
                {
                    name: value
                    for name, value in explicit(instance).items()
                    if name not in names
                }
            )
        )
    )


def drop_knowledge_from_base() -> None:
    """Let a stored `app.knowledge_dir` override apply over the test base."""
    drop_from_base("app.knowledge_dir", "app.default_model")
