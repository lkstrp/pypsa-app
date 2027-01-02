"""The slurm-ssh kind: a Slurm cluster reached over SSH."""
# ruff: noqa: ARG002 `build` takes the row and spec every kind receives

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.services.runs.compute.kinds.base import (
    BackendKind,
    Caps,
    KindCause,
    MeterSpec,
    UsageSource,
)
from runner.snakemake_args import parse as parse_snakemake_args

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence

    from pypsa_app.backend.models import ComputeBackendRow
    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner import Runtime

# Resolved against the login node's home at first use.
DEFAULT_REMOTE_ROOT = "~/pypsa-app"

# Seconds one backend's sweep may run over ssh.
SWEEP_BUDGET = 300.0
MIB = 1024 * 1024

# Slurm's own account of a kill, in a job log.
_KILL_LINE = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at", re.IGNORECASE
)
_KILL = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at .{0,200} due to",
    re.IGNORECASE,
)
_INFRA = re.compile(r"slurmstepd: error:|srun: error:|sbatch: error:")
_KILL_STATES = {"OUT_OF_MEMORY", "TIMEOUT"}
_INFRA_STATES = {
    "NODE_FAIL",
    "BOOT_FAIL",
    "PREEMPTED",
    "DEADLINE",
    "REVOKED",
    "CANCELLED",
}

_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_refs(value: str) -> str:
    """Expand every `${NAME}` in `value` from `os.environ`.

    Raises `ValueError` naming the first unset variable it hits.
    """

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        try:
            return os.environ[name]
        except KeyError:
            msg = f"references unset environment variable {name}"
            raise ValueError(msg) from None

    return _ENV_REF_RE.sub(_replace, value)


def _expand_local_path(value: str | None) -> str | None:
    """`${NAME}` expansion plus a leading `~` on the app host."""
    if value is None:
        return None
    return str(Path(_expand_env_refs(value)).expanduser())


def _check_remote_path(field: str, value: str) -> str:
    """Accept an absolute or `~`-rooted remote path, `~` resolved host-side later."""
    if value == "~" or value.startswith(("/", "~/")):
        return value
    msg = f"{field} must be an absolute path or start with ~/, got {value!r}"
    raise ValueError(msg)


class SlurmSshBackendSpec(BaseModel):
    """A Slurm cluster reached over SSH.

    Only `host` is needed. `user`, `key_path` and `known_hosts` are
    optional and, when absent, ssh's own config decides. Every string field
    may reference `${NAME}` environment variables, expanded from
    `os.environ` once the file is parsed. `key_path` and `known_hosts` also
    expand a leading `~` on the app host. `remote_root` and `pixi_cache_dir`
    are remote paths, absolute or starting with `~`, the latter resolved
    against the login node's home at first use. `pixi_cache_dir` defaults
    to `<remote_root>/.cache/pixi`.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: Literal["slurm-ssh"]
    host: str
    user: str | None = None
    key_path: str | None = None
    known_hosts: str | None = None
    remote_root: str = DEFAULT_REMOTE_ROOT
    pixi_cache_dir: str | None = None
    # Cap in MiB on the login node's output cache, unbounded when absent.
    cache_cap_mib: int | None = Field(default=None, ge=1)
    # Days an unused cache object or environment survives the site sweep.
    idle_days: int = Field(default=14, ge=1)
    profile: str = Field(default="slurm", min_length=1)
    snakemake_args: list[str] = Field(default_factory=list)
    # The backend a run lands on when the request names none, at most one.
    default: bool = False

    @model_validator(mode="after")
    def _expand_env_references(self) -> Self:
        self.host = _expand_env_refs(self.host)
        if self.user is not None:
            self.user = _expand_env_refs(self.user)
        self.key_path = _expand_local_path(self.key_path)
        self.known_hosts = _expand_local_path(self.known_hosts)
        self.remote_root = _check_remote_path(
            "remote_root", _expand_env_refs(self.remote_root)
        )
        if self.pixi_cache_dir is not None:
            self.pixi_cache_dir = _check_remote_path(
                "pixi_cache_dir", _expand_env_refs(self.pixi_cache_dir)
            )
        self.profile = _expand_env_refs(self.profile)
        self.snakemake_args = [_expand_env_refs(arg) for arg in self.snakemake_args]
        parse_snakemake_args(self.snakemake_args)
        return self


def _default_transport(spec: SlurmSshBackendSpec, project_id: uuid.UUID | None) -> Any:
    from pypsa_app.backend.services.runs.compute import (  # noqa: PLC0415 cycle
        slurm_transport,
    )

    return slurm_transport(spec, project_id)


class SlurmSshKind(BackendKind):
    name: ClassVar[str] = "slurm-ssh"
    spec: ClassVar[type[SlurmSshBackendSpec]] = SlurmSshBackendSpec  # ty: ignore[incompatible-mutable-override]
    caps: ClassVar[Caps] = Caps(remote_cache=True, file_configured=True)
    runtime: ClassVar[Runtime] = "slurm"

    def __init__(
        self,
        transport_for: Callable[[SlurmSshBackendSpec, uuid.UUID | None], Any]
        | None = None,
    ) -> None:
        self._transport_for = transport_for or _default_transport

    def build(
        self,
        row: ComputeBackendRow,
        spec: SlurmSshBackendSpec,
        project_id: uuid.UUID,
    ) -> ComputeBackend:
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415 cycle
            slurm_backend,
        )

        transport = self._transport_for(spec, project_id)
        return slurm_backend(transport, spec, self.runtime)

    def sweep(
        self,
        spec: SlurmSshBackendSpec,
        project_ids: Sequence[uuid.UUID],
        plan: Any,
        now: float | None,
    ) -> tuple[int, str | None]:
        """Prune the login node's cache: items deleted and the reason it did not run."""
        return asyncio.run(self._sweep(spec, project_ids, plan, now))

    async def _sweep(
        self,
        spec: SlurmSshBackendSpec,
        project_ids: Sequence[uuid.UUID],
        plan: Any,
        now: float | None,
    ) -> tuple[int, str | None]:
        transport = self._transport_for(spec, None)
        mirrors = [await transport.mirror_of(str(p)) for p in project_ids]
        cap = spec.cache_cap_mib * MIB if spec.cache_cap_mib else None
        keep = None if plan.env_keep is None else sorted(plan.env_keep)
        report = await transport.sweep(
            mirrors,
            keep,
            SWEEP_BUDGET,
            cap_bytes=cap,
            idle_days=spec.idle_days,
            now=now,
        )
        return report.objects + report.mirrors + report.envs, report.skip_reason

    def meter(self, row: ComputeBackendRow) -> MeterSpec:
        from pypsa_app.backend.models import Meter  # noqa: PLC0415 cycle

        return MeterSpec(
            meter=Meter.COMPUTE,
            resource=row.name,
            usage_source=UsageSource.BACKEND,
            slow_usage=True,
        )

    def classify_failure(self, log: str, exit_info: Any) -> KindCause:
        """Return Slurm's reading of a failed run.

        Covers kill and scheduler states, kill and infra log patterns, and the
        verdict line of `exit_info` (a `SchedulerVerdict`, None when the
        scheduler gave none).
        """
        from pypsa_app.backend.models import (  # noqa: PLC0415 cycle
            RunJobCauseClass,
        )

        state = (
            re.split(r"[ +]", exit_info.state.strip().upper(), maxsplit=1)[0]
            if exit_info is not None
            else ""
        )
        kill_line = next(
            (
                line.strip()
                for line in reversed(log.splitlines())
                if _KILL_LINE.search(line)
            ),
            None,
        )
        verdict_line = None
        if exit_info is not None:
            verdict_line = f"Slurm job {exit_info.job_id} ended {exit_info.state}"
            if exit_info.exit_code:
                verdict_line += f" (exit code {exit_info.exit_code})"
        override = None
        if state in _KILL_STATES or _KILL.search(log):
            override = RunJobCauseClass.RESOURCE_KILL
        elif state in _INFRA_STATES:
            override = RunJobCauseClass.SCHEDULER_INFRA
        return KindCause(
            kill_line=kill_line,
            verdict_line=verdict_line,
            override=override,
            fallback=RunJobCauseClass.SCHEDULER_INFRA if _INFRA.search(log) else None,
        )
