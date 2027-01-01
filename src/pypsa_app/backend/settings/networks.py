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

    conversion_memory_mb: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Megabytes of memory one conversion of a network file may use. Unset "
            "means 8192 or half of the machine's memory, whichever is less. Each "
            "conversion running at the same time has its own limit."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Networks"},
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
