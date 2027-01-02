"""Infrastructure: logging, telemetry, database, Redis and rate limits."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from pypsa_app.backend.settings.common import (
    DERIVED_DATABASE_URL,
    SettingsConflict,
    env_var,
)


class InfraSettings(BaseModel):
    """Infrastructure: logging, telemetry, database, Redis and rate limits."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    log_format: Literal["text", "json"] | None = Field(
        default=None,
        description=(
            "Log line format. Defaults to json in server mode, text in local mode."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    sentry_dsn: str | None = Field(
        default=None,
        description="Sentry DSN. Unset disables error tracking entirely.",
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Observability",
        },
    )

    sentry_environment: str = Field(
        default="production",
        description="Sentry environment tag.",
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Observability",
        },
    )

    telemetry_level: Literal["off", "metadata", "content"] = Field(
        default="off",
        description=(
            "What assistant tracing exports. off exports nothing, whatever the "
            "OTEL endpoint says. metadata exports span names, timings, token "
            "counts, tool names and salted user and project hashes, no prompt, "
            "tool argument, tool result or message content. content also exports "
            "that content, for an instance whose users have been told. "
            "Any level other than off needs PYPSA_APP_INFRA_TELEMETRY_SALT."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    telemetry_salt: SecretStr | None = Field(
        default=None,
        description=(
            "Per-instance secret that keys the user and project id hashes in "
            "exported traces. Required when PYPSA_APP_INFRA_TELEMETRY_LEVEL is "
            "not off."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    feedback_sink: str | None = Field(
        default=None,
        description=(
            "URL of the console feedback route the Send feedback dialog relays "
            "to. Local mode defaults to the public feedback endpoint; server "
            "mode has no default. Empty turns feedback off."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    feedback_sink_token: SecretStr | None = Field(
        default=None,
        description=(
            "Bearer token sent to the feedback sink, its only source. "
            "Without it the sink gets no bearer."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "both",
            "editable": "boot",
            "category": "Observability",
        },
    )

    feedback_staff: str = Field(
        default="",
        description=(
            "Comma-separated emails whose feedback reports carry the sender's "
            "email as `reporter`. Matching ignores case. Empty sends no reporter. "
            "Emails are not checked for verification, so list only addresses "
            "nobody else can register: keep registration verified or closed."
        ),
        json_schema_extra={
            "control": "list",
            "scope": "server",
            "editable": "boot",
            "category": "Observability",
        },
    )

    @property
    def feedback_staff_emails(self) -> frozenset[str]:
        """The staff emails as a set, entries stripped and lowercased."""
        return frozenset(
            e.strip().lower() for e in self.feedback_staff.split(",") if e.strip()
        )

    database_url: str = Field(
        default=DERIVED_DATABASE_URL,
        description=(
            "Database URL (SQLite and PostgreSQL are supported). "
            "Defaults to a SQLite file inside data_dir."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Database",
            "secret": True,
        },
    )

    db_reset_on_drift: bool = Field(
        default=False,
        description=(
            "On boot, drop and recreate the schema instead of refusing when the "
            "database is stamped with an unknown revision or its schema still "
            "differs from this build after the upgrade. For disposable stacks "
            "(dev.pypsa.org) only, never production data."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "boot",
            "category": "Database",
        },
    )

    redis_url: str | None = Field(
        default=None,
        description=(
            "Redis connection URL for caching, live streams and rate limits. Server "
            "mode requires one with a password, `redis://:<password>@<host>:6379/0`."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Redis",
        },
    )

    chart_cache_ttl: int = Field(
        default=86400,
        ge=1,
        description=(
            "Time-to-live in seconds for the chart render Redis cache entries."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Redis",
            "depends_on": "infra.redis_url",
        },
    )

    ratelimit_enabled: bool = Field(
        default=True,
        description=(
            "Enable per route rate limiting and the count of wrong passwords "
            "per account."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    ratelimit_default: str = Field(
        default="120/minute",
        description="Default per key rate limit applied to all routes but the store's",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    ratelimit_store: str = Field(
        default="3000/minute",
        description="Rate limit for the store routes, per run, user or address.",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    ratelimit_login: str = Field(
        default="5/minute;20/hour",
        description="Rate limit for the auth routes (setup, register, login).",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    ratelimit_expensive: str = Field(
        default="60/minute;600/hour",
        description=(
            "Rate limit for the app's expensive synchronous routes "
            "(network export, statistics and chart renders, map reads, board figures, "
            "folder zips, forks and store publishes)."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    ratelimit_feedback: str = Field(
        default="10/hour",
        description="Rate limit for feedback reports relayed to the console.",
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "editable": "restart",
            "category": "Rate limiting",
        },
    )

    trust_cloudflare_ip: bool = Field(
        default=False,
        description=(
            "Trust the CF-Connecting-IP header as the client IP for rate limiting. "
            "Only enable when the app sits behind a Cloudflare tunnel."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "live",
            "category": "Rate limiting",
        },
    )

    @model_validator(mode="after")
    def check_telemetry_salt(self) -> Self:
        salt = self.telemetry_salt
        if self.telemetry_level != "off" and (
            salt is None or not salt.get_secret_value()
        ):
            msg = (
                f"{env_var('infra.telemetry_level')} other than off requires "
                f"{env_var('infra.telemetry_salt')} to be set"
            )
            raise SettingsConflict(msg, "infra.telemetry_level", "infra.telemetry_salt")
        return self
