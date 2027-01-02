"""Types, constants and helpers shared by the settings domains and the model."""

import functools
import ipaddress
import secrets
import urllib.parse
from typing import Annotated, Any, Literal

import tldextract
from pydantic import AfterValidator, BaseModel, Field, SecretStr
from pydantic.fields import FieldInfo

from pypsa_app.ports import MAX_PORT, MIN_PORT

ENV_PREFIX = "PYPSA_APP_"

API_V1_PREFIX = "/api/v1"
SESSION_COOKIE_NAME = "pypsa_session"

# Sentinel database_url value meaning derive it from data_dir.
DERIVED_DATABASE_URL = "__derived_from_data_dir__"


# Host names local mode always answers. A wildcard bind adds nothing to them.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
WILDCARD_HOSTS = frozenset({"0.0.0.0", "[::]"})  # noqa: S104 names, not a bind

Scope = Literal["both", "server", "local"]
SCOPES: tuple[Scope, ...] = ("both", "server", "local")

# `boot` is env or default only, `restart` is read at startup, `live` at the next read.
Editable = Literal["boot", "restart", "live"]
EDITABLE_CLASSES: tuple[Editable, ...] = ("boot", "restart", "live")

# The job kinds a worker can claim, one per business row type.
JobKind = Literal[
    "run",
    "turn",
    "settle",
    "wake",
    "reconcile",
    "publish",
    "delivery",
    "stop",
    "archive_log",
    "meter",
    "email",
]
JOB_KINDS: tuple[JobKind, ...] = (
    "run",
    "turn",
    "settle",
    "wake",
    "reconcile",
    "publish",
    "delivery",
    "stop",
    "archive_log",
    "meter",
    "email",
)
# The lanes an operator names in PYPSA_APP_RUNS_WORKER_KINDS and caps, each job
# kind counts under one. `io` is the lane for short outbound I/O, so a stop does
# not wait behind long `task` children.
Capacity = Literal["run", "task", "turn", "io"]
WORKER_KIND_NAMES: tuple[Capacity, ...] = ("run", "task", "turn", "io")

# Database pool settings (PostgreSQL only)
DB_POOL_SIZE = 20
DB_MAX_OVERFLOW = 30
DB_POOL_TIMEOUT = 30
DB_POOL_RECYCLE = 3600


class SettingsConflict(ValueError):  # noqa: N818 names the clash, not a failure
    """A refused combination of settings, naming the dotted fields involved.

    The most specific field comes first: the one to change or leave out.
    """

    def __init__(self, msg: str, *fields: str) -> None:
        super().__init__(msg)
        self.fields: tuple[str, ...] = fields


class FileHostKey(BaseModel):
    """One HMAC key of the file-host link signer, named by `kid` inside tokens."""

    # Dot-free, a token is kid.payload.signature.
    kid: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    secret: SecretStr


FILE_HOST_DEFAULT_PORT = 8001


def _check_port(port: int) -> int:
    if not MIN_PORT <= port <= MAX_PORT:
        msg = f"port must be from {MIN_PORT} to {MAX_PORT}"
        raise ValueError(msg)
    return port


# A validator, not ge/le, so a low port's error names the whole range too.
Port = Annotated[int, AfterValidator(_check_port)]

FILE_HOST_MIN_SECRET_LENGTH = 32
# Secrets that ship in examples and dev defaults, publicly known.
FILE_HOST_PLACEHOLDER_SECRETS = frozenset(
    {"changeme", "dev-file-host-secret-not-for-production"}
)
FILE_HOST_DATA_HOSTS = (
    "cdn.plot.ly",
    # folium: Leaflet's marker icons, resolved at runtime beside leaflet.css.
    "cdn.jsdelivr.net",
    "tile.openstreetmap.org",
    "*.tile.openstreetmap.org",
    "*.basemaps.cartocdn.com",
    "basemaps.cartocdn.com",
)
FILE_HOST_CODE_HOSTS = (
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
    "cdn.plot.ly",
    "cdn.bokeh.org",
    "code.jquery.com",
    "netdna.bootstrapcdn.com",
    # pydeck: Bootstrap from maxcdn, plus a mapbox-gl.js it loads but never needs.
    "maxcdn.bootstrapcdn.com",
    "api.tiles.mapbox.com",
)
FILE_HOST_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

# The bundled snapshot only, so the boot rule never touches the network.
_registrable_domain = tldextract.TLDExtract(suffix_list_urls=())


def origin(url: str) -> str:
    parts = urllib.parse.urlparse(url)
    return f"{parts.scheme}://{parts.netloc}"


def is_loopback_host(host: str) -> bool:
    if host in FILE_HOST_LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def is_https_or_loopback(
    parsed: urllib.parse.ParseResult | urllib.parse.SplitResult,
) -> bool:
    """Whether the URL has a host and is https, or http on a loopback host."""
    host = parsed.hostname
    return bool(host) and (
        parsed.scheme == "https" or (parsed.scheme == "http" and is_loopback_host(host))
    )


def same_endpoint(a: object, b: object) -> bool:
    """Whether two values of an endpoint field name the same address.

    Outer whitespace and trailing slashes do not count, and `None` is a blank string.
    """

    def normal(value: object) -> object:
        if value is None:
            return ""
        return value.strip().rstrip("/") if isinstance(value, str) else value

    return normal(a) == normal(b)


def credential_url_problem(
    name: str, url: str, credential: str | None, *, http_host: str | None = None
) -> str | None:
    """Why the URL field `name` must not carry its credential, None when it may.

    User info in the URL counts as a credential. `http_host` is one more host that
    plain http may reach.
    """
    http_hosts = "a loopback host" + (f" or {http_host}" if http_host else "")
    problem = (
        f"{env_var(name)} must be an https:// URL with a host, or http:// for "
        f"{http_hosts}, because a credential is sent to it"
    )
    keyed = bool(credential and credential.strip())
    try:
        parsed = urllib.parse.urlparse(url.strip())
        secure = is_https_or_loopback(parsed) or (
            http_host is not None
            and (parsed.scheme, parsed.hostname) == ("http", http_host)
        )
    except ValueError:
        return problem if keyed or "@" in url else None
    if not keyed and "@" not in parsed.netloc:
        return None
    return None if secure else problem


def site_of(host: str) -> str:
    """Return the registrable domain of `host`.

    It is the last label when no suffix is known.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return host
    parts = _registrable_domain(host)
    return parts.top_domain_under_public_suffix or host.rsplit(".", 1)[-1]


@functools.cache
def ephemeral_file_host_key() -> FileHostKey:
    """Local mode's per-process key, so links die with the process."""
    return FileHostKey(kid="local", secret=SecretStr(secrets.token_urlsafe(32)))


class LlmPrice(BaseModel):
    """One model's price in the billing currency per million tokens.

    Defined here, not in ``schemas``, because settings imports no backend module.
    """

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(default=0, ge=0)
    cache_write: float = Field(default=0, ge=0)


def extra(info: FieldInfo) -> dict[str, Any]:
    """Return the field's `json_schema_extra` markers, empty when it has none."""
    marker = info.json_schema_extra
    return marker if isinstance(marker, dict) else {}


def env_var(name: str) -> str:
    """Return the environment variable of a dotted field name (`runs.sync_interval`)."""
    return ENV_PREFIX + name.replace(".", "_").upper()
