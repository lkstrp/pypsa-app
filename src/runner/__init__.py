"""runner - a toolkit for running workflow jobs in processes and microVMs.

The public door of the run path: job types, events, errors, the `JobSurface`
protocol, the app-directory helpers and the site sweep. The modules behind it
are private (leading underscore). The independent toolkits (`runner.calls`,
`runner.contentstore`, `runner.plugin.pypsa_app_snapshot`, `runner.sitetier`,
`runner.snakemake_args`, `runner.pixi`, `runner.exechost.client`) are their own
doors.

This package runs on every `runner.*` import, so the top level loads only the
light type modules. Events, local exec, the slurm types and the site sweep load on
first access (PEP 562).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from runner._checkpoint import checkpoint
from runner._control import APP_DIR, Stream, contained_path, validate_job_id
from runner._errors import (
    DeliveryHeld,
    DeliveryLost,
    EnvBusyError,
    EnvInstallError,
    ExecBudgetError,
    ExecutorError,
    FolderSendError,
    HostUnreachableError,
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    NoLockfileError,
    RunnerBusyError,
    RuntimeUnavailableError,
    TransportError,
    VmBusyError,
    VmHostError,
    VmImageError,
    WorkdirBusyError,
)
from runner._models import (
    FolderSend,
    HealthResponse,
    JobCreate,
    JobStatusResponse,
    Runtime,
    SiteStore,
    TailResponse,
    UsageSample,
    is_store_host,
    vm_headroom_mib,
)
from runner._protocols import JobSurface
from runner.plugin.pypsa_app_snapshot import GIT_ENV_NAMES, hardened_env

if TYPE_CHECKING:
    from runner._env import subprocess_env
    from runner._events import (
        MAX_JOB_ROWS,
        SCHEMA_VERSION,
        Benchmark,
        Error,
        JobError,
        JobFinished,
        JobInfo,
        JobStarted,
        ParsedEvents,
        Progress,
        Rulegraph,
        RunEvent,
        WorkflowStarted,
        exception_line,
        parse_events,
    )
    from runner._factory import (
        LocalSpec,
        SlurmSpec,
        build_job_surface,
        open_slurm_site,
    )
    from runner._folder import Item, Rules, Sent, apply_one, remove_cleared
    from runner._local import LocalExec
    from runner._rsync_transfer import (
        Fetched,
        RsyncTransfer,
        retire,
        was_sent,
    )
    from runner._sitesweep import (
        control_dirs,
        live_digests,
        mark_hub_owned,
        pending_proposal_digests,
        prune_envs,
        sweep,
        undelivered,
    )
    from runner._transfer import (
        BucketTransfer,
        DeliveryAnswer,
        DeliveryState,
        Site,
        SiteTransfer,
    )
    from runner._transports.slurm_envs import RemoteEnvStore
    from runner._transports.slurm_ssh import (
        ProfileError,
        ProfileResources,
        SlurmSshTransport,
    )

_LAZY: dict[str, str] = {
    **dict.fromkeys(
        (
            "MAX_JOB_ROWS",
            "SCHEMA_VERSION",
            "RunEvent",
            "exception_line",
            "parse_events",
            "Benchmark",
            "Error",
            "JobError",
            "JobFinished",
            "JobInfo",
            "JobStarted",
            "ParsedEvents",
            "Progress",
            "Rulegraph",
            "WorkflowStarted",
        ),
        "runner._events",
    ),
    "LocalExec": "runner._local",
    "subprocess_env": "runner._env",
    **dict.fromkeys(
        ("LocalSpec", "SlurmSpec", "build_job_surface", "open_slurm_site"),
        "runner._factory",
    ),
    **dict.fromkeys(
        (
            "SlurmSshTransport",
            "ProfileError",
            "ProfileResources",
        ),
        "runner._transports.slurm_ssh",
    ),
    "RemoteEnvStore": "runner._transports.slurm_envs",
    **dict.fromkeys(
        (
            "BucketTransfer",
            "DeliveryAnswer",
            "DeliveryState",
            "Site",
            "SiteTransfer",
        ),
        "runner._transfer",
    ),
    **dict.fromkeys(
        ("Item", "Rules", "Sent", "apply_one", "remove_cleared"), "runner._folder"
    ),
    **dict.fromkeys(
        ("Fetched", "RsyncTransfer", "retire", "was_sent"),
        "runner._rsync_transfer",
    ),
    **dict.fromkeys(
        (
            "control_dirs",
            "live_digests",
            "mark_hub_owned",
            "pending_proposal_digests",
            "prune_envs",
            "sweep",
            "undelivered",
        ),
        "runner._sitesweep",
    ),
}


def __getattr__(name: str) -> object:
    module = _LAZY.get(name)
    if module is None:
        msg = f"module {__name__!r} has no attribute {name!r}"
        raise AttributeError(msg)
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


__all__ = [
    "APP_DIR",
    "GIT_ENV_NAMES",
    "MAX_JOB_ROWS",
    "SCHEMA_VERSION",
    "Benchmark",
    "BucketTransfer",
    "DeliveryAnswer",
    "DeliveryHeld",
    "DeliveryLost",
    "DeliveryState",
    "EnvBusyError",
    "EnvInstallError",
    "Error",
    "ExecBudgetError",
    "ExecutorError",
    "Fetched",
    "FolderSend",
    "FolderSendError",
    "HealthResponse",
    "HostUnreachableError",
    "Item",
    "JobCreate",
    "JobError",
    "JobFinished",
    "JobInfo",
    "JobNotFoundError",
    "JobStarted",
    "JobStatusResponse",
    "JobSurface",
    "LaunchError",
    "LocalExec",
    "LocalRunsDisabledError",
    "LocalSpec",
    "NoLockfileError",
    "ParsedEvents",
    "ProfileError",
    "ProfileResources",
    "Progress",
    "RemoteEnvStore",
    "RsyncTransfer",
    "Rulegraph",
    "Rules",
    "RunEvent",
    "RunnerBusyError",
    "Runtime",
    "RuntimeUnavailableError",
    "Sent",
    "Site",
    "SiteStore",
    "SiteTransfer",
    "SlurmSpec",
    "SlurmSshTransport",
    "Stream",
    "TailResponse",
    "TransportError",
    "UsageSample",
    "VmBusyError",
    "VmHostError",
    "VmImageError",
    "WorkdirBusyError",
    "WorkflowStarted",
    "apply_one",
    "build_job_surface",
    "checkpoint",
    "contained_path",
    "control_dirs",
    "exception_line",
    "hardened_env",
    "is_store_host",
    "live_digests",
    "mark_hub_owned",
    "open_slurm_site",
    "parse_events",
    "pending_proposal_digests",
    "prune_envs",
    "remove_cleared",
    "retire",
    "subprocess_env",
    "sweep",
    "undelivered",
    "validate_job_id",
    "vm_headroom_mib",
    "was_sent",
]
