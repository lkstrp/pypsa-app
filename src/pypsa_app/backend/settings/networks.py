"""Network uploads and caches."""

from pydantic import BaseModel, ConfigDict, Field


class NetworksSettings(BaseModel):
    """Network uploads and caches."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_upload_size_mb: int = Field(
        default=2000,
        ge=1,
        description="Maximum network file upload size in megabytes",
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Networks",
        },
    )

    import_timeout: int = Field(
        default=1800,
        ge=60,
        description=(
            "Seconds a network import from a URL may take in total "
            "before it is abandoned"
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Networks",
        },
    )

    record_cache_size: int = Field(
        default=8,
        ge=1,
        description=(
            "Open network records kept per process; "
            "eviction drops the least recently opened one, closing it once idle."
        ),
        json_schema_extra={"scope": "both", "editable": "boot", "category": "Networks"},
    )
