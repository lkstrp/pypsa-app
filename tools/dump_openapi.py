"""Dump the FastAPI OpenAPI spec to the repo-root openapi.json.

No single mode mounts every router, so the spec merges a server app with a local one.

Run after changing backend routes or schemas through `make api-types`, which also
regenerates the frontend types from the file.
"""

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import Settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Explicit configs, not the developer's env file, so the dump is deterministic.
os.environ.pop("PYPSA_APP_ENV_FILE", None)

# Its mere existence, not its content, is what makes the server-mode app
# mount the runs router the same way a real deployment's
# PYPSA_APP_RUNS_BACKENDS_FILE would (`Settings.runs_enabled`). The content is never
# parsed here.
_tmp_dir = tempfile.TemporaryDirectory()
_backends_file = Path(_tmp_dir.name) / "backends.yaml"
_backends_file.write_text("backends: []\n")

# Placeholder values, nothing connects while reading the schema.
_SERVER = Settings(
    mode="server",
    app={"base_url": "https://app.example.invalid"},
    store={
        "file_host_url": "https://usercontent.example.net",
        "file_host_keys": [
            {"kid": "dummy", "secret": "dummy-spec-dump-secret-0123456789abcdef"}
        ],
        "bucket_endpoint": "http://bucket.invalid:3900",
        "bucket_name": "dummy",
        "bucket_access_key_id": "dummy",
        "bucket_secret_access_key": "dummy-spec-dump",
    },
    infra={
        "database_url": "postgresql://dummy:dummy@localhost:5432/dummy",
        "redis_url": "redis://:pw@localhost:6379/0",
    },
    runs={
        "backends_file": str(_backends_file),
        "exec_host_url": "http://exec-host:8000",
        "exec_host_secret": "dummy-spec-dump-secret",
    },
    auth={
        "oidc_issuer_url": "https://idp.example.invalid",
        "oidc_client_id": "dummy-spec-dump",
        "oidc_client_secret": "dummy-spec-dump",
    },
)
_LOCAL = Settings(mode="local")


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> None:
    """Add paths and schemas from extra that base does not already carry."""
    for path, item in extra.get("paths", {}).items():
        base["paths"].setdefault(path, item)
    base_schemas = base.setdefault("components", {}).setdefault("schemas", {})
    for name, schema in extra.get("components", {}).get("schemas", {}).items():
        base_schemas.setdefault(name, schema)


spec = create_app(_SERVER).openapi()
_merge(spec, create_app(_LOCAL, require_local_token=False).openapi())

# Pin the version, the setuptools_scm dev version changes every commit and only
# churns the diff. The frontend types don't use it.
spec["info"]["version"] = "0"

out = Path(__file__).parent.parent / "openapi.json"
out.write_text(json.dumps(spec, indent=1, sort_keys=True) + "\n")
logger.info("Wrote %s (%d paths)", out, len(spec["paths"]))

_tmp_dir.cleanup()
