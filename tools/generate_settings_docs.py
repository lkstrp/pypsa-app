"""Generate .env.example and markdown docs from the settings.

Renders the app's own settings, walked from `settings.meta.FIELDS` and grouped
by `CATEGORY_ORDER` (`PYPSA_APP_<DOMAIN>_<FIELD>` names), then the exec host's
`VmSettings` (`VM_<FIELD>` names) and `ExecHostSettings` (`EXEC_HOST_<FIELD>`
names, `EXEC_RUNTIME` for `runtime`), from `runner._vm` and `runner.exechost._settings`.
The exec host's sections render commented, since compose's `environment:`
blocks set them, not the app's dotenv file. The exceptions are the names in
`COMPOSE_SETS`. Compose interpolates them from the dotenv file into the app's
own variables, so the template sets those and leaves the app's commented.
"""

import logging
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from pypsa_app.backend.settings import (
    CATEGORY_ORDER,
    DERIVED_DATABASE_URL,
    FIELDS,
    MODE_DEFAULTS,
    FieldSpec,
)
from pypsa_app.backend.settings.common import extra
from runner._vm import VmSettings
from runner.exechost._settings import ExecHostSettings

ROOT = Path(__file__).parent.parent
logger = logging.getLogger(__name__)

# Fields rendered commented even though their example is a value: it is a
# placeholder the operator must replace (a weak one is refused at boot).
ALWAYS_COMMENTED = frozenset({"store.file_host_keys"})

# Fields rendered uncommented with this fixed value instead of the code
# default, so the generated env example actually boots server mode.
SERVER_TEMPLATE: dict[str, str] = {
    "mode": "server",
    "app.base_url": "https://pypsa.example.com",
    "store.file_host_url": "https://pypsa-usercontent.example.net",
    "app.data_dir": "/var/lib/pypsa-app",
    "infra.database_url": "postgresql://pypsa_app:changeme@localhost:5432/pypsa_app",
    "infra.redis_url": "redis://:changeme@localhost:6379/0",
    "store.bucket_endpoint": "http://localhost:3900",
    "store.bucket_name": "pypsa-app",
    "store.bucket_access_key_id": "changeme",
    "store.bucket_secret_access_key": "changeme",
}

# App field to the compose variable its `environment:` entry is filled from,
# which wins over the dotenv file.
COMPOSE_SETS: dict[str, str] = {
    "app.port": "APP_PORT",
    "runs.exec_runtime": "EXEC_RUNTIME",
    "runs.exec_host_secret": "EXEC_HOST_SECRET",
}

# Category to a paragraph shown above its table in the docs.
CATEGORY_NOTES: dict[str, str] = {
    "Rate limiting": (
        "Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` too, or all visitors "
        "count as one address. See "
        "[Behind a reverse proxy](../README.md#behind-a-reverse-proxy)."
    ),
}

DOCKER_VARS = """
# Docker Compose
# --------------
# These variables are used by Docker Compose and the containers it starts, not by the
# app's own settings.

# PostgreSQL settings (used by the postgres container and to build the database URL)
POSTGRES_DB=pypsa_app
POSTGRES_USER=pypsa_app
POSTGRES_PASSWORD=changeme

# Redis password, required and URL-safe, e.g. from `openssl rand -hex 32`
# (used by the redis container and to build the Redis URL)
REDIS_PASSWORD=

# Port compose publishes the app on
APP_PORT=8000

# Address or network the api sees your reverse proxy come from, read by the web
# server itself. Never `*`. See "Behind a reverse proxy" in README.md.
# FORWARDED_ALLOW_IPS=
"""


def format_val(v: Any) -> str | None:
    # Required fields carry PydanticUndefined, not a real default, so render blank.
    # DERIVED_DATABASE_URL is an internal sentinel, not a value to set,
    # render it blank too.
    if v is None or v is PydanticUndefined or v == DERIVED_DATABASE_URL:
        return None
    return str(v).lower() if isinstance(v, bool) else str(v)


def default_for_env(name: str, field: FieldInfo) -> Any:
    """Return the default the env template shows, the server one."""
    per_mode = MODE_DEFAULTS.get(name)
    return field.default if per_mode is None else per_mode["server"]


def default_for_docs(name: str, field: FieldInfo) -> str | None:
    per_mode = MODE_DEFAULTS.get(name)
    if per_mode is None:
        val = format_val(field.default)
        return None if val is None else f"`{val}`"
    return ", ".join(f"`{v}` ({mode})" for mode, v in per_mode.items())


def is_commented(name: str, field: FieldInfo) -> bool:
    dep = extra(field).get("depends_on")
    if not dep:
        return default_for_env(name, field) is None
    return FIELDS[dep].info.default in (None, False)


def grouped_fields() -> dict[str, list[FieldSpec]]:
    groups: dict[str, list[FieldSpec]] = defaultdict(list)
    for spec in FIELDS.values():
        groups[spec.category].append(spec)
    return {cat: groups[cat] for cat in CATEGORY_ORDER if cat in groups}


def exec_host_process_fields() -> dict[str, list[tuple[str, FieldInfo]]]:
    """Return the exec host's fields as (env name, field), grouped by `category`."""
    groups: dict[str, list[tuple[str, FieldInfo]]] = defaultdict(list)
    for name, field in VmSettings.model_fields.items():
        groups[extra(field)["category"]].append((f"VM_{name.upper()}", field))
    for name, field in ExecHostSettings.model_fields.items():
        env_name = "EXEC_RUNTIME" if name == "runtime" else f"EXEC_HOST_{name.upper()}"
        groups[extra(field)["category"]].append((env_name, field))
    return groups


def render_env_field(
    lines: list[str],
    env_name: str,
    field: FieldInfo,
    *,
    name: str | None = None,
    force_commented: bool = False,
) -> None:
    """Append one field's `.env.example` lines (comment + KEY=value).

    `name` is the dotted app setting name, None for an exec host variable.
    """
    if field.description:
        lines.append(f"# {field.description}")
    if name in COMPOSE_SETS:
        lines.append(f"# Compose sets this from {COMPOSE_SETS[name]}.")
        force_commented = True
    if name in SERVER_TEMPLATE:
        val: str | None = SERVER_TEMPLATE[name]
        prefix = ""
    else:
        val = format_val(default_for_env(name or "", field))
        if val is None:
            val = extra(field).get("example")
        commented = force_commented or is_commented(name or "", field)
        prefix = "# " if commented or name in ALWAYS_COMMENTED else ""
    lines += [f"{prefix}{env_name}={val or ''}", ""]


def render_doc_section(
    heading: str, rows: Sequence[tuple[str, str | None, FieldInfo, str, str]]
) -> list[str]:
    """One `## heading` with its note and table.

    The rows are (env name, name, field, mode, editable).
    """
    lines = [f"## {heading}", ""]
    if heading in CATEGORY_NOTES:
        lines += [CATEGORY_NOTES[heading], ""]
    lines += [
        "| Variable | Description | Default | Mode | Editable |",
        "|----------|-------------|---------|------|----------|",
    ]
    for env_name, name, field, mode, editable in rows:
        default_str = default_for_docs(name or "", field) or "-"
        description = field.description or ""
        lines.append(
            f"| `{env_name}` | {description} | {default_str} | {mode} | {editable} |"
        )
    lines.append("")
    return lines


def generate_env() -> str:
    lines = [
        "# Copy this file to .env and adjust values as needed.",
        "# This template configures a server-mode deployment (the compose stack).",
        "# Local mode reads the same names from the environment or an env file, and",
        "# docs/configuration.md gives each name's scope. No file is read unless",
        "# --env-file or PYPSA_APP_ENV_FILE names one.",
        "",
    ]
    for cat, specs in grouped_fields().items():
        lines += [f"# {cat}", "# " + "-" * len(cat), ""]
        for spec in specs:
            render_env_field(lines, spec.env_var, spec.info, name=spec.name)

    for heading, fields in exec_host_process_fields().items():
        lines += [f"# {heading}", "# " + "-" * len(heading), ""]
        for env_name, field in fields:
            render_env_field(
                lines,
                env_name,
                field,
                force_commented=env_name not in COMPOSE_SETS.values()
                or not format_val(field.default),
            )

    return "\n".join(lines) + DOCKER_VARS


def generate_docs() -> str:
    lines = [
        "# Configuration Reference",
        "",
        "Environment variables for PyPSA App.",
        "",
        (
            "No env file is read unless `--env-file` or `PYPSA_APP_ENV_FILE` names "
            "one. The process environment outranks the file. The file supplies only "
            "the app's own settings: set any other variable, such as `OTEL_*` or one "
            "a backends file references, in the process environment."
        ),
        "",
        (
            "The app's own settings are `PYPSA_APP_<DOMAIN>_<FIELD>`, plus "
            "`PYPSA_APP_MODE`. "
            "The Mode column reads `both`, `server` or `local` for the app's own "
            "settings, the modes that may set the variable (read from the app's "
            "own env file); `vm` marks a variable that "
            "only the exec host reads (`VM_` prefix); `exec-host` "
            "marks a variable read by the separate exec host process "
            "(`EXEC_HOST_` prefix, `EXEC_RUNTIME`), which alone runs jobs and "
            "tool calls. "
            "Neither is set through the app's own env file. "
            "The Editable column reads `boot` (env or default only), `restart` "
            "(editable and stored, applied at startup) or `live` (applied at the "
            "next read) for the app's own settings, `-` for the exec host's."
        ),
        "",
    ]
    for cat, specs in grouped_fields().items():
        rows = [
            (spec.env_var, spec.name, spec.info, spec.scope, spec.editable)
            for spec in specs
        ]
        lines += render_doc_section(cat, rows)

    for heading, fields in exec_host_process_fields().items():
        lines += render_doc_section(
            heading,
            [
                (
                    env_name,
                    None,
                    field,
                    "vm" if env_name.startswith("VM_") else "exec-host",
                    "-",
                )
                for env_name, field in fields
            ],
        )
    return "\n".join(lines)


if __name__ == "__main__":
    (ROOT / "compose/.env.example").write_text(generate_env())
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/configuration.md").write_text(generate_docs())
    logger.info("Generated compose/.env.example and docs/configuration.md")
