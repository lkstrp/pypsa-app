"""The root settings model: the mode, one sub-model per domain, the derived values.

Mode becomes policy only here, as derived values and properties on `Settings`.
"""

import logging
import os
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self, cast

import yaml
from pydantic import Field, PrivateAttr, model_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from pypsa_app.backend.settings.agent import AgentSettings
from pypsa_app.backend.settings.app import AppSettings, knowledge_root
from pypsa_app.backend.settings.auth import AuthSettings
from pypsa_app.backend.settings.billing import BillingSettings
from pypsa_app.backend.settings.common import (
    DERIVED_DATABASE_URL,
    ENV_PREFIX,
    FILE_HOST_DEFAULT_PORT,
    FILE_HOST_LOOPBACK_NAMES,
    FILE_HOST_MIN_SECRET_LENGTH,
    FILE_HOST_PLACEHOLDER_SECRETS,
    LOOPBACK_HOSTS,
    WILDCARD_HOSTS,
    Capacity,
    FileHostKey,
    SettingsConflict,
    credential_url_problem,
    env_var,
    ephemeral_file_host_key,
    is_https_or_loopback,
    is_loopback_host,
    origin,
    site_of,
)
from pypsa_app.backend.settings.infra import InfraSettings
from pypsa_app.backend.settings.katalog import KatalogSettings
from pypsa_app.backend.settings.networks import NetworksSettings
from pypsa_app.backend.settings.renamed import renamed_env_problem
from pypsa_app.backend.settings.runs import RunsSettings
from pypsa_app.backend.settings.store import StoreSettings
from pypsa_app.ports import MAX_PORT
from runner import is_store_host

logger = logging.getLogger(__name__)

# The exec host's service name in compose/compose.yaml, on a private Docker network.
EXEC_HOST_SERVICE = "exec-host"


def backends_declared(path: Path) -> bool:
    """Whether the backends file names any backend.

    A file that cannot be read or has another shape counts too, so that
    `load_backends_file` still gets to report it.
    """
    try:
        doc = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        return False
    except (OSError, ValueError, yaml.YAMLError):
        return True
    return not (isinstance(doc, dict) and doc.get("backends") == [])


def runs_enabled_for(
    *, is_local: bool, local_backend_enabled: bool, backends_declared: bool
) -> bool:
    """Local mode always runs, server needs the local backend or a declared one."""
    return is_local or local_backend_enabled or backends_declared


FEEDBACK_SINK_LOCAL_DEFAULT = "https://feedback.pypsa.org/api/feedback"

# Each sub-model field's static default is its server value. A sub-model default
# cannot see the root `mode`, so `apply_mode_defaults` derives the mode's value
# for each key that is not explicit. Local runs on the user's own machine, so its
# agent limits are looser, and it reports feedback to the public feedback endpoint.
MODE_DEFAULTS: Mapping[str, Mapping[Literal["local", "server"], Any]] = {
    "agent.tool_call_budget": {"local": 60, "server": 25},
    "agent.exec_timeout": {"local": 600, "server": 120},
    "agent.turn_timeout": {"local": 1800, "server": 600},
    "agent.exec_output_cap": {"local": 262144, "server": 32768},
    "infra.feedback_sink": {"local": FEEDBACK_SINK_LOCAL_DEFAULT, "server": None},
}

_EMPTY_SINK_KEY = ENV_PREFIX.lower() + "infra_feedback_sink"


class _EmptyFeedbackSink(PydanticBaseSettingsSource):
    """Keeps an empty feedback sink that `env_ignore_empty` would drop.

    `source` reads the same env or dotenv files with empties kept. Only an
    empty feedback sink is passed on, so it beats the mode default.
    """

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        source: EnvSettingsSource,
    ) -> None:
        super().__init__(settings_cls)
        self._empty = source.env_vars.get(_EMPTY_SINK_KEY) == ""

    def get_field_value(
        self,
        field: Any,  # noqa: ARG002
        field_name: str,
    ) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return {"infra": {"feedback_sink": ""}} if self._empty else {}


_RENAMED_KEY = "__renamed_env__"

# Not a field, so setting it inside the env file has no effect.
_ENV_FILE_VAR = f"{ENV_PREFIX}ENV_FILE"


def _named_env_file() -> Path | None:
    """Return the file `PYPSA_APP_ENV_FILE` names, None when it is unset or empty."""
    name = os.environ.get(_ENV_FILE_VAR)
    if not name:
        return None
    path = Path(name)
    # pydantic-settings would skip a missing file and start on the wrong settings.
    # A pipe yields its content once, and every process builds its own settings.
    if not path.is_file():
        msg = f"{_ENV_FILE_VAR} names {name!r}, which is not a regular file"
        raise ValueError(msg)
    return path


class _RenamedEnv(PydanticBaseSettingsSource):
    """Hands `refuse_renamed_env` the pre-rename env names set in the env or dotenv.

    A source cannot raise a `ValidationError`, so the validator raises it.
    """

    def __init__(
        self,
        settings_cls: type[BaseSettings],
        *sources: EnvSettingsSource,
    ) -> None:
        super().__init__(settings_cls)
        merged: dict[str, str | None] = {}
        for source in sources:
            merged |= source.env_vars
        self._problem = renamed_env_problem(merged)

    def get_field_value(
        self,
        field: Any,  # noqa: ARG002
        field_name: str,
    ) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return {_RENAMED_KEY: self._problem} if self._problem else {}


class Settings(BaseSettings):
    """Process configuration, built in layers."""

    _runs_enabled: bool = PrivateAttr()

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="_",
        env_nested_max_split=1,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
        frozen=True,
        # The input holds every secret, and a failed boot logs the error.
        hide_input_in_errors=True,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Add the named env file, the empty feedback sink and the old-name refusal."""
        dotenv = cast("DotEnvSettingsSource", dotenv_settings)
        if dotenv.env_file is None and (named := _named_env_file()) is not None:
            dotenv = DotEnvSettingsSource(settings_cls, env_file=named)
        return (
            init_settings,
            _RenamedEnv(
                settings_cls,
                cast("EnvSettingsSource", env_settings),
                dotenv,
            ),
            env_settings,
            _EmptyFeedbackSink(
                settings_cls, EnvSettingsSource(settings_cls, env_ignore_empty=False)
            ),
            dotenv,
            _EmptyFeedbackSink(
                settings_cls,
                DotEnvSettingsSource(
                    settings_cls, env_file=dotenv.env_file, env_ignore_empty=False
                ),
            ),
            file_secret_settings,
        )

    mode: Literal["local", "server"] = Field(
        default="local",
        description=(
            "Deployment mode. local is single-user on SQLite, "
            "server is multi-user on PostgreSQL."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Application",
        },
    )
    app: AppSettings = Field(default_factory=AppSettings)
    store: StoreSettings = Field(default_factory=StoreSettings)
    infra: InfraSettings = Field(default_factory=InfraSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    networks: NetworksSettings = Field(default_factory=NetworksSettings)
    katalog: KatalogSettings = Field(default_factory=KatalogSettings)
    runs: RunsSettings = Field(default_factory=RunsSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    billing: BillingSettings = Field(default_factory=BillingSettings)

    # Paths

    @property
    def data_dir_path(self) -> Path:
        """Computed absolute path to data directory."""
        return Path(self.app.data_dir).resolve()

    @property
    def projects_path(self) -> Path:
        """Project workdirs root, explicit value or a directory under data_dir."""
        if self.app.projects_root:
            return Path(self.app.projects_root)
        return self.data_dir_path / "projects"

    @property
    def store_path(self) -> Path:
        """Content store root, explicit value or a directory under data_dir."""
        if self.store.local_dir:
            return Path(self.store.local_dir)
        return self.data_dir_path / "store"

    @property
    def record_pins_path(self) -> Path:
        """Root of the private views and copies that untrusted files are read through.

        Records can be hard-linked into it, and no guest sees it.
        """
        return self.projects_path / ".pins"

    @property
    def knowledge_path(self) -> Path:
        """Root of the knowledge base: `knowledge_dir` if set, else the bundled tree."""
        return knowledge_root(self.app.knowledge_dir)

    @property
    def runs_path(self) -> Path:
        """Root of the app-side per-run console log storage."""
        return self.data_dir_path / "runs"

    @property
    def scratch_path(self) -> Path:
        """Directory for short-lived per-request temp files such as exports."""
        return self.data_dir_path / "scratch"

    @property
    def backends_file_path(self) -> Path:
        """The explicit backends_file value, or backends.yaml under data_dir."""
        if self.runs.backends_file:
            return Path(self.runs.backends_file)
        return self.data_dir_path / "backends.yaml"

    # Mode policy

    @property
    def is_local(self) -> bool:
        return self.mode == "local"

    @property
    def data_dir_private(self) -> bool:
        """Local mode keeps the data dir and database readable by the owner only."""
        return self.mode == "local"

    @property
    def backends_editable(self) -> bool:
        """The app may edit its own backends file, server mode leaves it to ops."""
        return self.mode == "local"

    @property
    def data_dir_confined(self) -> bool:
        """File paths must stay under `data_dir`, except in local mode."""
        return self.mode == "server"

    @property
    def in_process_exec_allowed(self) -> bool:
        """Runs may execute in the app's own process, which holds server secrets."""
        return self.mode == "local"

    @property
    def serves_publicly(self) -> bool:
        """The CLI binds all interfaces, opens no browser and adopts no TARGET."""
        return self.mode == "server"

    @property
    def snapshots_enabled(self) -> bool:
        """Projects keep versions and run snapshots, local mode reads the disk."""
        return self.mode == "server"

    @property
    def auth_enabled(self) -> bool:
        """Auth is on in server mode, off in local mode."""
        return self.mode == "server"

    @property
    def open_signup(self) -> bool:
        """Anyone can create an account that works without an admin's approval."""
        return (
            self.auth_enabled
            and self.auth.registration_enabled
            and not self.auth.registration_approval
        )

    @property
    def local_files_enabled(self) -> bool:
        """The app may browse and register directories on the user's disk."""
        return self.mode == "local"

    @property
    def feedback_pseudonymized(self) -> bool:
        """The relay hashes the user and drops the transcript snapshot."""
        return self.mode == "server"

    @property
    def ratelimit_active(self) -> bool:
        """Rate limiting only applies in server mode."""
        return self.mode == "server" and self.infra.ratelimit_enabled

    @property
    def resolved_log_format(self) -> Literal["text", "json"]:
        """log_format if set, else json in server mode, text in local mode."""
        if self.infra.log_format is not None:
            return self.infra.log_format
        return "text" if self.is_local else "json"

    @property
    def redis_enabled(self) -> bool:
        """Redis backs the cache, rate limits and the turn log when a URL is set."""
        return self.infra.redis_url is not None

    @property
    def allowed_hosts(self) -> frozenset[str] | None:
        """Host names local mode answers, or None in server mode (no check).

        IPv6 names are bracketed, as they appear in a Host header.
        """
        if self.mode != "local":
            return None
        hosts = set(LOOPBACK_HOSTS)
        bind = (self.app.bind_host or "").strip().lower()
        if bind and not bind.startswith("[") and ":" in bind:
            bind = f"[{bind}]"
        if bind and bind not in WILDCARD_HOSTS:
            hosts.add(bind)
        return frozenset(hosts)

    @property
    def feedback_enabled(self) -> bool:
        """Feedback is relayed to a sink; an empty sink turns it off."""
        return bool(self.infra.feedback_sink)

    @property
    def feedback_sink_bearer(self) -> str | None:
        """Bearer for the feedback sink: the sink token, None without one."""
        token = self.infra.feedback_sink_token
        return (token.get_secret_value() or None) if token is not None else None

    @property
    def runs_enabled(self) -> bool:
        """Whether runs are on, decided once at construction (`decide_runs_enabled`)."""
        return self._runs_enabled

    @property
    def smtp_enabled(self) -> bool:
        """Whether SMTP email notifications are configured."""
        return self.auth.smtp_host is not None

    @property
    def store_bucket_enabled(self) -> bool:
        """The bucket exists exactly in server mode, which requires it."""
        return not self.is_local

    @property
    def api_docs_enabled(self) -> bool:
        """`/docs` and `/redoc` load CDN scripts, so only local mode serves them."""
        return self.is_local

    @property
    def run_tokens_enabled(self) -> bool:
        """Run bearer tokens exist exactly when the bucket does."""
        return self.store_bucket_enabled

    @property
    def public_base_url(self) -> str:
        """`app.base_url` for the server-mode paths that build links, which need it."""
        if not self.app.base_url:
            msg = f"{env_var('app.base_url')} is not set"
            raise RuntimeError(msg)
        return self.app.base_url

    @property
    def app_origins(self) -> list[str]:
        """Origins the file host lets read its responses (CORS) and embed it."""
        if not self.is_local:
            return [origin(self.public_base_url)]
        app = self.app
        origins = [origin(app.base_url)] if app.base_url else []
        if app.port is not None:
            origins += [
                f"http://localhost:{app.port}",
                f"http://127.0.0.1:{app.port}",
            ]
            # The CLI opens the app on its bind host, so that origin embeds too.
            bind = (app.bind_host or "").strip().lower()
            if bind and not bind.startswith("[") and ":" in bind:
                bind = f"[{bind}]"
            bind_origin = f"http://{bind}:{app.port}"
            if bind and bind not in WILDCARD_HOSTS and bind_origin not in origins:
                origins.append(bind_origin)
        return origins

    @property
    def cors_origin_list(self) -> list[str]:
        """The entries of `app.cors_origins`."""
        return [o.strip() for o in self.app.cors_origins.split(",") if o.strip()]

    @property
    def trusted_origins(self) -> frozenset[str]:
        """Origins whose pages may change data."""
        return frozenset(self.app_origins + self.cors_origin_list)

    @property
    def file_host_keyring(self) -> list[FileHostKey]:
        """The signing keys, the first signs. Local mode falls back to a random one."""
        if self.store.file_host_keys:
            return self.store.file_host_keys
        return [ephemeral_file_host_key()]

    @property
    def store_host(self) -> str:
        """host[:port] the store plugin talks to, empty when there is no store."""
        if self.store_bucket_enabled:
            return urllib.parse.urlparse(
                self.store.app_url or self.public_base_url
            ).netloc
        if self.is_local:
            return urllib.parse.urlparse(self.app.upstream_url).netloc
        return ""

    @property
    def resolved_exec_runtime(self) -> Literal["disabled", "unsafe-process", "microvm"]:
        """`runs.exec_runtime`, pinned to 'unsafe-process' in local mode."""
        if self.is_local:
            return "unsafe-process"
        return self.runs.exec_runtime

    @property
    def exec_active(self) -> bool:
        """Whether job and tool-call execution is available at all."""
        return self.resolved_exec_runtime != "disabled"

    @property
    def local_backend_enabled(self) -> bool:
        """Whether the exec host is offered as the `local` run backend."""
        return self.exec_active and (self.is_local or self.runs.local_enabled)

    @property
    def worker_kind_set(self) -> frozenset[Capacity]:
        """The capacities this worker serves."""
        return frozenset(cast("Capacity", k) for k in self.runs.kinds())

    @property
    def worker_caps(self) -> dict[Capacity, int]:
        """Concurrent jobs per capacity, one capped at 0 is never claimed."""
        return {
            "run": self.runs.worker_runs,
            "task": self.runs.worker_tasks,
            "turn": self.runs.worker_turns,
            "io": self.runs.worker_io,
        }

    # Cross-domain validators, the renamed env names and the mode matrix first

    @model_validator(mode="before")
    @classmethod
    def refuse_renamed_env(cls, data: Any) -> Any:
        if isinstance(data, dict) and (problem := data.pop(_RENAMED_KEY, None)):
            raise ValueError(problem)
        return data

    @model_validator(mode="after")
    def validate_mode_matrix(self) -> Self:
        # Must run before the derivations, whose writes would mark a field as
        # user-set otherwise.
        from pypsa_app.backend.settings.meta import (  # noqa: PLC0415
            FIELD_SCOPES,
            explicit,
        )

        for name in sorted(explicit(self)):
            scope = FIELD_SCOPES[name]
            if scope not in ("both", self.mode):
                msg = (
                    f"{env_var(name)} is a {scope}-mode setting and "
                    f"{env_var('mode')}={self.mode}"
                )
                raise SettingsConflict(msg, name)
        self._check_https_urls()
        self._check_llm_url()
        self._check_exec_host_url()
        return self

    @model_validator(mode="after")
    def apply_mode_defaults(self) -> Self:
        """Fill each mode-dependent field the user left unset."""
        for name, per_mode in MODE_DEFAULTS.items():
            domain, _, field = name.partition(".")
            if field not in getattr(self, domain).model_fields_set:
                self._derive(name, per_mode[self.mode])
        return self

    def _derive(self, name: str, value: object) -> None:
        """Write a derived value to the sub-model, never as an explicit field."""
        domain, _, field = name.partition(".")
        sub = getattr(self, domain)
        # A frozen model rejects attribute assignment, so write the dict.
        sub.__dict__[field] = value
        sub.__pydantic_fields_set__.discard(field)

    def _check_https_urls(self) -> None:
        """Accept an https URL, or http for a loopback host.

        The plugins speak plain http only to `localhost`, `127.0.0.1` and `::1`, so
        the URLs they use take no other loopback name.

        The feedback sink gets the same rule since the relay sends it a bearer,
        and so does a server's file host, whose URLs carry signed grants. A
        local file host on a LAN bind may stay plain http.
        """
        urls = [
            ("app.upstream_url", self.app.upstream_url),
            ("infra.feedback_sink", self.infra.feedback_sink),
        ]
        if not self.is_local:
            urls.append(("store.file_host_url", self.store.file_host_url))
            urls.append(("store.app_url", self.store.app_url))
        for name, url in urls:
            if not url:
                continue
            parsed = urllib.parse.urlparse(url)
            plugin_refuses = (
                name in {"app.upstream_url", "store.app_url"}
                and parsed.scheme == "http"
                and parsed.hostname not in FILE_HOST_LOOPBACK_NAMES
            )
            if plugin_refuses or not is_https_or_loopback(parsed):
                msg = (
                    f"{env_var(name)} must be an https:// URL with a host, "
                    "or http:// for a loopback host"
                )
                raise SettingsConflict(msg, name)

    def _check_llm_url(self) -> None:
        """Ask for https, or a loopback host, once the LLM URL carries a credential.

        The conflict names the key first, because a boot that dropped a stored URL
        instead would send the key to the default provider.
        """
        key = (self.agent.llm_api_key or "").strip()
        name = "agent.llm_base_url"
        problem = credential_url_problem(name, self.agent.llm_base_url, key)
        if problem is not None:
            fields = ("agent.llm_api_key", name) if key else (name,)
            raise SettingsConflict(problem, *fields)

    def _check_exec_host_url(self) -> None:
        """Ask for the same of the exec host, whose secret is a bearer.

        Its compose service may stay plain http.
        """
        url = self.runs.exec_host_url
        if not url:
            return
        name = "runs.exec_host_url"
        problem = credential_url_problem(
            name, url, self.runs.exec_host_secret, http_host=EXEC_HOST_SERVICE
        )
        if problem is not None:
            raise SettingsConflict(problem, name, "runs.exec_host_secret")

    @model_validator(mode="after")
    def validate_file_host(self) -> Self:
        """Keep project files off the app's site, and resolve the file host port."""
        if self.is_local:
            self._check_local_file_host()
            if self.store.file_host_port is None and self.app.port is not None:
                derived = self.app.port + 1
                if derived > MAX_PORT:
                    msg = (
                        f"{env_var('app.port')} leaves no room for the derived "
                        f"{env_var('store.file_host_port')} (at most {MAX_PORT}); "
                        "use a lower "
                        f"{env_var('app.port')} (--port) or set "
                        f"{env_var('store.file_host_port')} explicitly"
                    )
                    raise SettingsConflict(msg, "app.port", "store.file_host_port")
                self._derive("store.file_host_port", derived)
            return self
        self._check_server_file_host()
        self._check_store_host()
        if self.store.file_host_port is None:
            self._derive("store.file_host_port", FILE_HOST_DEFAULT_PORT)
        return self

    def _check_local_file_host(self) -> None:
        # The default links name localhost, which a browser resolves to
        # 127.0.0.1 or ::1 only, so any other bind needs its own URL.
        bind = (self.app.bind_host or "").strip().lower().strip("[]")
        if (
            bind
            and bind not in FILE_HOST_LOOPBACK_NAMES
            and not self.store.file_host_url
        ):
            msg = (
                f"{env_var('store.file_host_url')} is required when "
                f"{env_var('app.bind_host')} is not a loopback name, the default file "
                "links name localhost; set it to a URL that reaches the bind"
            )
            raise SettingsConflict(msg, "store.file_host_url", "app.bind_host")

    def _check_store_host(self) -> None:
        """Refuse a store host the run launch would reject at the first run."""
        if not self.store_bucket_enabled or is_store_host(self.store_host):
            return
        name = "store.app_url" if self.store.app_url else "app.base_url"
        msg = (
            f"{env_var(name)} must be a host[:port] URL the store plugin can "
            "reach; use a hostname or an IPv4 address"
        )
        raise SettingsConflict(msg, name)

    def _check_server_file_host(self) -> None:
        store = self.store
        if not self.app.base_url:
            msg = f"{env_var('app.base_url')} is required in {env_var('mode')}=server"
            raise SettingsConflict(msg, "app.base_url")
        if not store.file_host_url:
            msg = (
                f"{env_var('store.file_host_url')} is required in "
                f"{env_var('mode')}=server"
            )
            raise SettingsConflict(msg, "store.file_host_url")
        if not store.file_host_keys:
            msg = (
                f"{env_var('store.file_host_keys')} is required in "
                f"{env_var('mode')}=server"
            )
            raise SettingsConflict(msg, "store.file_host_keys")
        for key in store.file_host_keys:
            secret = key.secret.get_secret_value()
            if (
                secret.lower() in FILE_HOST_PLACEHOLDER_SECRETS
                or len(secret) < FILE_HOST_MIN_SECRET_LENGTH
            ):
                msg = (
                    f"{env_var('store.file_host_keys')} has a key that is a "
                    f"placeholder or shorter than {FILE_HOST_MIN_SECRET_LENGTH} "
                    "characters; generate one with python -c 'import secrets; "
                    "print(secrets.token_urlsafe(32))'"
                )
                raise SettingsConflict(msg, "store.file_host_keys")
        app_host = (urllib.parse.urlparse(self.app.base_url).hostname or "").lower()
        file_host = (urllib.parse.urlparse(store.file_host_url).hostname or "").lower()
        if not file_host:
            msg = f"{env_var('store.file_host_url')} must have a host"
            raise SettingsConflict(msg, "store.file_host_url")
        if is_loopback_host(app_host) and is_loopback_host(file_host):
            return
        if is_loopback_host(file_host) and not is_loopback_host(app_host):
            msg = (
                f"{env_var('store.file_host_url')} is required for a public "
                "deployment: its host is loopback, which the browser can not reach "
                f"beside the {env_var('app.base_url')} host"
            )
            raise SettingsConflict(msg, "store.file_host_url", "app.base_url")
        if file_host == app_host or site_of(file_host) == site_of(app_host):
            msg = (
                f"{env_var('store.file_host_url')} must be on another registrable "
                f"domain than {env_var('app.base_url')}, or a script in a served "
                "file could reach the app's cookies"
            )
            raise SettingsConflict(msg, "store.file_host_url", "app.base_url")

    @model_validator(mode="after")
    def validate_bucket_set(self) -> Self:
        if self.is_local:  # validate_mode_matrix rejects them with a clearer error
            return self
        parts = {
            "store.bucket_endpoint": self.store.bucket_endpoint,
            "store.bucket_name": self.store.bucket_name,
            "store.bucket_access_key_id": self.store.bucket_access_key_id,
            "store.bucket_secret_access_key": self.store.bucket_secret_access_key,
        }
        missing = [env_var(k) for k, v in parts.items() if not v]
        if missing:
            msg = f"Server mode requires the bucket, missing: {', '.join(missing)}"
            raise SettingsConflict(msg, *parts)
        return self

    @model_validator(mode="after")
    def refuse_unconfined_open_signup(self) -> Self:
        """Keep people nobody has approved from running code without isolation."""
        if self.open_signup and self.runs.exec_runtime == "unsafe-process":
            msg = (
                f"{env_var('auth.registration_approval')}=false lets anyone sign up "
                f"and run code, which {env_var('runs.exec_runtime')}=unsafe-process "
                "does not isolate; turn approval on, or set the runtime to microvm "
                "or disabled"
            )
            raise SettingsConflict(
                msg,
                "auth.registration_approval",
                "auth.registration_enabled",
                "runs.exec_runtime",
            )
        return self

    @model_validator(mode="after")
    def resolve_database_url(self) -> Self:
        if self.infra.database_url == DERIVED_DATABASE_URL:
            self._derive(
                "infra.database_url", f"sqlite:///{self.data_dir_path}/pypsa-app.db"
            )
        return self

    @model_validator(mode="after")
    def decide_runs_enabled(self) -> Self:
        """Decide runs once, by `runs_enabled_for`."""
        self._runs_enabled = runs_enabled_for(
            is_local=self.is_local,
            local_backend_enabled=self.local_backend_enabled,
            backends_declared=backends_declared(self.backends_file_path),
        )
        return self
