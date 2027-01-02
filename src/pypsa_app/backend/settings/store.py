"""The content store and the file host."""

import json

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.settings.common import (
    FILE_HOST_CODE_HOSTS,
    FILE_HOST_DATA_HOSTS,
    FILE_HOST_DEFAULT_PORT,
    FileHostKey,
    Port,
)


class StoreSettings(BaseModel):
    """The content store and the file host."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    app_url: str | None = Field(
        default=None,
        description=(
            "URL a run's store plugin reaches the app at, when it differs from "
            "PYPSA_APP_APP_BASE_URL, such as a loopback port forwarded to the "
            "api inside the deployment's network. Defaults to "
            "PYPSA_APP_APP_BASE_URL; the shipped compose "
            "file defaults it to the api's loopback port, which the slurm "
            "fixture forwards, so set it to an https URL a remote cluster reaches."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Application",
            "label": "Store URL",
        },
    )

    local_dir: str | None = Field(
        default=None,
        description=(
            "Directory of the content-addressed store for run files fetched from "
            "compute backends. Defaults to a directory inside data_dir."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "live",
            "category": "Application",
            "label": "Store dir",
        },
    )

    file_host_url: str | None = Field(
        default=None,
        description=(
            "Public URL of the file host, which serves project files from "
            "its own site. Subdomains of its host carry one piece of content "
            "each. Required in server mode, where it must be https (http "
            "only for a loopback host) and sit on another registrable "
            "domain than PYPSA_APP_APP_BASE_URL. A public "
            "PYPSA_APP_APP_BASE_URL needs its own PYPSA_APP_STORE_FILE_HOST_URL, "
            "since a loopback one is refused."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "File host",
        },
    )

    file_host_port: Port | None = Field(
        default=None,
        description=(
            "Port the file host listens on inside the api process. Defaults "
            f"to {FILE_HOST_DEFAULT_PORT} in server mode and to the app port "
            "plus one in local mode."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "File host",
        },
    )

    file_host_keys: list[FileHostKey] = Field(
        default_factory=list,
        description=(
            "Link signing keys as a JSON list of {kid, secret} objects. The "
            "first key signs, all of them verify, so a rotation lists the new "
            "key first. Required in server mode, where each secret needs at "
            "least 32 characters and may not be a placeholder: generate one "
            "with python -c 'import secrets; print(secrets.token_urlsafe(32))'. "
            "Local mode without keys signs with a random key per process."
        ),
        json_schema_extra={
            "example": '[{"kid": "k1", "secret": "<generated secret>"}]',
            "secret": True,
            "scope": "both",
            "editable": "boot",
            "category": "File host",
        },
    )

    file_link_inline_ttl: int = Field(
        default=300,
        ge=1,
        description="Lifetime in seconds of inline and text file links",
        json_schema_extra={
            "restricts": True,
            "scope": "both",
            "editable": "restart",
            "category": "File host",
        },
    )

    file_link_download_ttl: int = Field(
        default=3600,
        ge=1,
        description="Lifetime in seconds of download and zip file links",
        json_schema_extra={
            "restricts": True,
            "scope": "both",
            "editable": "restart",
            "category": "File host",
        },
    )

    file_link_zip_max_entries: int = Field(
        default=50_000,
        ge=1,
        description=(
            "Most files a folder zip link may hold, since one cached manifest "
            "lists them all"
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "File host",
        },
    )

    file_host_code_hosts: list[str] = Field(
        default_factory=lambda: list(FILE_HOST_CODE_HOSTS),
        description=(
            "Hosts a served HTML page may load scripts and styles from, as a JSON list"
        ),
        json_schema_extra={
            "restricts": True,
            "example": json.dumps(FILE_HOST_CODE_HOSTS),
            "scope": "both",
            "editable": "restart",
            "category": "File host",
        },
    )

    file_host_data_hosts: list[str] = Field(
        default_factory=lambda: list(FILE_HOST_DATA_HOSTS),
        description=(
            "Hosts a served HTML page may fetch data and images from, as a JSON list"
        ),
        json_schema_extra={
            "restricts": True,
            "example": json.dumps(FILE_HOST_DATA_HOSTS),
            "scope": "both",
            "editable": "restart",
            "category": "File host",
        },
    )

    bucket_endpoint: str | None = Field(
        default=None,
        description="S3 endpoint URL of the shared content store bucket.",
        json_schema_extra={
            "example": "https://s3.example.com",
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    bucket_name: str | None = Field(
        default=None,
        description="Name of the shared content store bucket.",
        json_schema_extra={
            "example": "pypsa-app",
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    bucket_access_key_id: str | None = Field(
        default=None,
        description="Access key id for the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    bucket_secret_access_key: str | None = Field(
        default=None,
        description="Secret access key for the shared content store bucket.",
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    bucket_region: str = Field(
        default="garage",
        description="Signing region of the shared content store bucket.",
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    presign_seconds: int = Field(
        default=3600,
        ge=60,
        description="Lifetime in seconds of presigned bucket URLs.",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    part_size: int = Field(
        default=5 * 1024**3,
        ge=1,
        description=(
            "Largest single object in bytes in the shared content store; the "
            "store keeps blobs above it as chunks of this size. The default "
            "is the AWS single-PUT limit, Garage accepts larger values."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    max_blob_bytes: int = Field(
        default=50 * 1024**3,
        ge=1,
        description=(
            "Largest blob in bytes an upload to the shared content store may "
            "declare. Lowering it also refuses new publishes that upload a "
            "larger file the project already holds."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    lazy_min_bytes: int = Field(
        default=16 * 1024**2,
        ge=0,
        description=(
            "Smallest linked file in bytes the hub keeps as a dangling link into "
            "the tier when it materialises a project; it is fetched from the "
            "shared content store when someone opens it. Smaller files and "
            "git-tracked files are fetched up front."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    retention_runs: int = Field(
        default=10,
        ge=0,
        description=(
            "Newest run versions kept per project, whatever their age. "
            "Only run versions count."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    retention_days: int = Field(
        default=30,
        ge=0,
        description=(
            "Days a version is kept after a newer one replaced it, whatever made it."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    cache_cap_bytes: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Cap in bytes on the shared output cache, counted over pointer file "
            "sizes. The collector drops least recently used entries above it. "
            "Unset keeps the cache unbounded."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    gc_grace_seconds: int = Field(
        default=604800,
        ge=0,
        description=(
            "Seconds a blob stays unreachable, and its bucket object older, "
            "before the collector deletes it. The default is 7 days, which is "
            "also the time to notice a lost database before its files go."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    gc_interval_seconds: int = Field(
        default=3600,
        ge=0,
        description=("Minimum seconds between collector passes."),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    site_cap_bytes: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Cap in bytes on a site tier, enforced by the hub sweep. Unset "
            "keeps it unbounded."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    site_idle_days: int = Field(
        default=14,
        ge=1,
        description=(
            "Days an unused site tier object or environment survives the hub sweep."
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    sweep_interval_seconds: int = Field(
        default=3600,
        ge=0,
        description=("Minimum seconds between hub site sweeps."),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    exclude_patterns: list[str] = Field(
        default=[],
        description=(
            "Workdir path patterns excluded from every snapshot and from what a "
            "Slurm run sends and fetches, as a JSON list of fnmatch patterns. A "
            "pattern also excludes everything under a matching directory, so "
            "`results` covers a whole directory. This is "
            "the one way to keep paths out of the store. The config and record the "
            "app writes into a run's folder are never excluded."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Runs",
            "restricts": True,
        },
    )
