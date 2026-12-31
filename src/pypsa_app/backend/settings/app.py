"""Application: URLs, ports, directories, map and model defaults."""

import urllib.parse
from pathlib import Path
from typing import Self

from platformdirs import user_data_dir
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from knowledge import KnowledgeError, Registry, default_root
from pypsa_app.backend.settings.common import (
    Port,
    SettingsConflict,
    env_var,
)


def knowledge_root(knowledge_dir: str | None) -> Path:
    """`knowledge_dir` if set, else the bundled knowledge tree."""
    if knowledge_dir:
        return Path(knowledge_dir).expanduser().resolve()
    return default_root()


class AppSettings(BaseModel):
    """Application: URLs, ports, directories, map and model defaults."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    upstream_url: str = Field(
        default="",
        description=(
            "URL of the hosted pypsa-app instance this local install consumes "
            "services from (today: shared content store reads)."
        ),
        json_schema_extra={
            "scope": "local",
            "editable": "live",
            "category": "Application",
        },
    )

    base_url: str | None = Field(
        default=None,
        description=(
            "Publicly accessible URL of the application. Required in server "
            "mode, optional in local mode."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )

    port: Port | None = Field(
        default=None,
        description=(
            "Port the CLI serves the app on, set by `--port`. Local mode "
            "derives the allowed app origins and the file host port from it."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )

    bind_host: str | None = Field(
        default=None,
        description=(
            "Host the CLI bound to, set by `--host`. Local mode also accepts "
            "requests addressed to it, unless it is a wildcard."
        ),
        json_schema_extra={
            "scope": "local",
            "editable": "boot",
            "category": "Application",
        },
    )

    data_dir: str = Field(
        default_factory=lambda: user_data_dir("pypsa-app", "PyPSA"),
        description=(
            "File storage directory to store application data and network files"
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )

    projects_root: str | None = Field(
        default=None,
        description=(
            "Root directory for project workdirs. "
            "Defaults to a directory inside data_dir."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Application",
        },
    )

    osm_tiles_url: str = Field(
        default="https://tiles.openfreemap.org/planet/20261004_113936_pt",
        description=(
            "Vector tile build (OpenMapTiles schema, `{z}/{x}/{y}.pbf` under it) "
            "the chart maps draw their water, roads, borders and towns from, "
            "fetched by the server and kept under the data dir. Pinned so a "
            "chart renders the same twice. Empty or `none` draws the maps "
            "without that context and makes no request, for a deployment "
            "without egress."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    osm_tiles_cache_cap_bytes: int | None = Field(
        default=2 * 1024**3,
        ge=0,
        description=(
            "Cap in bytes on the chart map tiles kept under the data dir, over "
            "all tile builds. The oldest tiles are deleted above it. "
            "Setting the environment variable to `none` keeps the cache unbounded."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    map_style_url: str = Field(
        default="https://tiles.openfreemap.org/styles/positron",
        description="MapLibre style URL used for the map in light mode",
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    map_style_url_dark: str = Field(
        default="https://tiles.openfreemap.org/styles/dark",
        description="MapLibre style URL used for the map in dark mode",
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    default_model: str = Field(
        default="pypsa-eur",
        description=(
            "Registry model id a new project is bound to when its creation names none."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    knowledge_dir: str | None = Field(
        default=None,
        description=(
            "Registry root (holding `general/` and `models/`) to read the "
            "assistant's knowledge base from instead of the bundled one, e.g. "
            "from a checkout. Read in place, cards are re-read on every call."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
        },
    )

    templates_dir: str | None = Field(
        default=None,
        description=(
            "Directory holding one packed source tree per registry model at "
            "`<templates_dir>/<model_id>/`. In server mode the app publishes "
            "each as the model's template on start. The image packs its trees "
            "at `/app/workflows`, which `compose/compose.yaml` sets."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Application",
        },
    )

    cors_origins: str = Field(
        default="",
        description=(
            "Comma-separated list of other origins a browser may call the API from. "
            "Listed origins may also change data, which `*` does not grant. "
            "Empty allows no other origin."
        ),
        json_schema_extra={
            "restricts": True,
            "control": "list",
            "scope": "server",
            "editable": "restart",
            "category": "Application",
        },
    )

    @field_validator("osm_tiles_cache_cap_bytes", mode="before")
    @classmethod
    def parse_no_cap(cls, value: object) -> object:
        """Read `none` as no cap, since an empty env value means the default."""
        if isinstance(value, str) and value.strip().lower() == "none":
            return None
        return value

    @model_validator(mode="after")
    def validate_knowledge_dir(self) -> Self:
        root = knowledge_root(self.knowledge_dir)
        if self.knowledge_dir and not (
            (root / "general" / "topics").is_dir() and (root / "models").is_dir()
        ):
            msg = (
                f"{env_var('app.knowledge_dir')} must point at the root of a "
                "knowledge checkout, with general/topics/ and models/ directories"
            )
            raise SettingsConflict(msg, "app.knowledge_dir")
        return self

    @model_validator(mode="after")
    def validate_osm_tiles_url(self) -> Self:
        """Accept empty, `none` or an http(s) URL with a host and a valid port."""
        url = self.osm_tiles_url.strip()
        if url.lower() in ("", "none"):
            return self
        parsed = urllib.parse.urlparse(url)
        try:
            parsed.port  # noqa: B018 - raises on a malformed port
        except ValueError:
            parsed = parsed._replace(scheme="")
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            msg = (
                f"{env_var('app.osm_tiles_url')} must be an http(s):// URL with a "
                "host, or empty or none"
            )
            raise SettingsConflict(msg, "app.osm_tiles_url")
        return self

    @model_validator(mode="after")
    def validate_default_model(self) -> Self:
        try:
            known = Registry.open(knowledge_root(self.knowledge_dir)).ids()
        except KnowledgeError as exc:
            raise SettingsConflict(str(exc), "app.knowledge_dir") from exc
        if self.default_model in known:
            return self
        msg = (
            f"{env_var('app.default_model')} must be a registry model id, known "
            f"models: {', '.join(known) or 'none'}"
        )
        raise SettingsConflict(msg, "app.default_model", "app.knowledge_dir")
