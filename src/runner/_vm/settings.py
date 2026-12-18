"""The microVM host's `VM_*` environment surface, read by the exec host."""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from runner._models import vm_headroom_mib
from runner._vm.host import host_cpu_count, host_memory_mib
from runner.pixi import PixiLayout

_VM_CATEGORY = "VM host"

# Cache-dir-shaped fields: each must be an absolute path when set.
_CACHE_DIR_FIELDS = ("store_dir", "pixi_dir", "download_cache_dir")


class VmSettings(BaseSettings):
    """The exec host's `VM_*` surface: image, sizing per job class, shared caches.

    `store_dir` also holds the output cache's tier root, see
    `ExecHostSettings.runner_config`.
    """

    model_config = SettingsConfigDict(
        env_prefix="VM_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    image: str | None = Field(
        default=None,
        description=(
            "Guest image booted for every microvm job class - a snakemake "
            "dry-run, a real run, and the assistant's tool-call VM - a "
            "tarball path or a registry reference. Required wherever a "
            "microvm runtime boots any of them."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    pixi_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to the pixi directory: `cache` holds the package "
            "cache shared across every VM, `envs` the one installed "
            "environment per lock hash. Required wherever a microvm runtime "
            "is configured."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each environment install VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    install_timeout: int = Field(
        default=1800,
        ge=60,
        description=(
            "Seconds an environment install may take. Callers waiting on "
            "another install give up 60 seconds after this."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    download_cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared download cache, mounted into every VM."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    store_dir: str = Field(
        description=(
            "Absolute path to the run-files store volume: the content store and the "
            "shared output cache's tier root under `tier/`, the root the tool VM "
            "sees a per-project view of. Required, the exec host refuses to start "
            "without it."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    cache_quota_mib: int = Field(
        default=512000,
        ge=1,
        description="Quota in MiB for a VM's shared cache bind mounts.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    workdir_quota_mib: int = Field(
        default=204800,
        ge=1,
        description="Quota in MiB for a VM's workdir bind mount.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    tool_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each tool-call VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    dryrun_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each dry-run VM.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_cpus: int | None = Field(
        default=None,
        ge=1,
        description=(
            "vCPUs for a run VM. Unset resolves to the host's core count "
            "minus one (see resolved_run_cpus)."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_memory_mib: int | None = Field(
        default=None,
        ge=1024,
        description=(
            "Memory in MiB for a run VM. Unset resolves to the host's "
            "memory minus headroom for the caller's concurrent-VM cap (see "
            "resolved_run_memory_mib)."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_rootfs_mib: int = Field(
        default=8192,
        description="Root filesystem size in MiB for a run VM's guest disk.",
        json_schema_extra={"category": _VM_CATEGORY},
    )
    run_env: dict[str, str] = Field(
        default={},
        description=(
            "Extra environment variables for every run VM, e.g. a solver "
            "license path. Never overrides the guest's own keys."
        ),
        json_schema_extra={"category": _VM_CATEGORY},
    )

    @model_validator(mode="after")
    def _require_absolute_paths(self) -> VmSettings:
        for name in _CACHE_DIR_FIELDS:
            value = getattr(self, name)
            if value is not None and not PurePosixPath(value).is_absolute():
                msg = f"VM_{name.upper()} must be an absolute path"
                raise ValueError(msg)
        return self

    @property
    def pixi_layout(self) -> PixiLayout | None:
        """The pixi layout, `None` when `pixi_dir` is unset."""
        if self.pixi_dir is not None:
            return PixiLayout.from_root(self.pixi_dir)
        return None

    @property
    def resolved_run_cpus(self) -> int:
        """`run_cpus`, or the host's core count minus one when unset."""
        if self.run_cpus is not None:
            return self.run_cpus
        return max(1, host_cpu_count() - 1)

    def resolved_run_memory_mib(self, max_vms: int) -> int:
        """Return `run_memory_mib`, or the host's memory minus headroom when unset.

        The headroom is for `max_vms` concurrent run VMs.
        """
        if self.run_memory_mib is not None:
            return self.run_memory_mib
        return max(1024, host_memory_mib() - vm_headroom_mib(max_vms))
