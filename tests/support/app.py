"""Build the real app for each shape of deployment, without serving it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from tests.support.settings import merged, settings_override
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

# Server mode needs both URLs, but nothing connects until lifespan.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://:pw@localhost:6379/0"
VERSION_PATH = f"{API_V1_PREFIX}/version/"
# Local mode refuses the TestClient default host `testserver`.
LOCAL_BASE_URL = "http://localhost"


def build(**overrides: object) -> FastAPI:
    """An app from the installed settings, rebuilt through the helper only when
    overridden: legacy attribute patches (server-only fields in local mode)
    would not survive a revalidation."""
    # No listener: route tests bind no ports. create_app seeds the origin from settings.
    return create_app(
        settings_override(**overrides) if overrides else None,
        serve_file_host=False,
        require_local_token=False,
    )


def build_authenticated(**overrides: object) -> FastAPI:
    """A server-mode app with auth on and the rate limiter off."""
    # Limiter off, or every request over the app would count against Redis.
    return build(
        **merged(
            {
                "mode": "server",
                "infra": {
                    "database_url": POSTGRES_URL,
                    "redis_url": REDIS_URL,
                    "ratelimit_enabled": False,
                },
            },
            overrides,
        )
    )


def build_both_modes(root: Path) -> dict[str, FastAPI]:
    """The app of each mode with its optional routes on, so its schema is whole.

    `root` receives the backends file the server's run routes need.
    """
    backends = root / "backends.yaml"
    backends.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    server = build_authenticated(
        auth={
            "oidc_issuer_url": "https://idp.example.com",
            "oidc_client_id": "client",
            "oidc_client_secret": "secret",
        },
        runs={"backends_file": str(backends)},
    )
    local = create_app(
        Settings(mode="local"), worker_factory=IdleWorker, require_local_token=False
    )
    return {"server": server, "local": local}


def paths(app: FastAPI) -> set[str]:
    """The route paths of `app`'s OpenAPI schema."""
    return set(app.openapi()["paths"])
