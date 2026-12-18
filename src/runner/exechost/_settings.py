"""The exec host's own environment configuration."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from runner._config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.pixi import PixiLayout
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from runner._vm import VmSettings

_CATEGORY = "Exec host"


class ExecHostSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EXEC_HOST_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    runtime: Literal["disabled", "unsafe-process", "microvm"] = Field(
        default="disabled",
        validation_alias="EXEC_RUNTIME",
        description=(
            "Runtime the exec host runs jobs and tool calls under: microvm "
            "confines each to a libkrun microVM, unsafe-process runs them "
            "unconfined on the host, disabled serves no tool calls."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    secret: str = Field(
        min_length=16,
        description="Bearer secret every exec-host request except /health carries.",
        json_schema_extra={"category": _CATEGORY},
    )
    projects_root: str = Field(
        description="Absolute path to the projects directory the exec host serves.",
        json_schema_extra={"category": _CATEGORY},
    )
    max_vms: int = Field(
        default=4,
        ge=1,
        description="Cap on concurrently live run and call VMs together.",
        json_schema_extra={"category": _CATEGORY},
    )
    busy_wait: float = Field(
        default=30.0,
        ge=0,
        description="Seconds a tool call waits for a free VM slot before a 503.",
        json_schema_extra={"category": _CATEGORY},
    )
    pixi_path: str = Field(
        default="pixi",
        description="Path to the `pixi` binary.",
        json_schema_extra={"category": _CATEGORY},
    )
    launch_timeout: float = Field(
        default=10.0,
        gt=0,
        description=(
            "Seconds a launched run counts as queued while its pid file "
            "may still appear."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    cache_quota_mib: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Cap in MiB on the exec host's output cache, which its sweep trims "
            "least recently used first. Unset keeps the cache unbounded."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    idle_days: int = Field(
        default=14,
        ge=1,
        description=(
            "Days an unused output-cache object or environment survives the "
            "exec host's sweep. A projects root or store dir shared with the "
            "hub carries a `.hub-owned` marker and is left to the hub sweep."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    host: str = Field(
        default="0.0.0.0",  # noqa: S104 the exec host listens on the private network
        description="Interface the exec host binds.",
        json_schema_extra={"category": _CATEGORY},
    )
    port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Port the exec host binds.",
        json_schema_extra={"category": _CATEGORY},
    )

    @field_validator("projects_root")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            msg = "EXEC_HOST_PROJECTS_ROOT must be an absolute path"
            raise ValueError(msg)
        return value

    def runner_config(self, vm: VmSettings) -> RunnerConfig:
        """Return the `RunnerConfig` for this host."""
        return RunnerConfig(
            local_runtime=self.runtime,
            default_snakemake_args=list(DEFAULT_SNAKEMAKE_ARGS),
            pixi_path=self.pixi_path,
            launch_timeout=self.launch_timeout,
            site_tier=tier_root(vm.store_dir),
            pixi=vm.pixi_layout or PixiLayout.from_root(f"{self.projects_root}/.pixi"),
            install_timeout=vm.install_timeout,
        )
