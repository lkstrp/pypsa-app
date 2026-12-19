"""Runs: sync, limits, callbacks, backends, execution and workers."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.settings.common import (
    WORKER_KIND_NAMES,
    env_var,
)


class RunsSettings(BaseModel):
    """Runs: sync, limits, callbacks, backends, execution and workers."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    worker_kinds: str = Field(
        default="run,task,turn,io",
        description=(
            "Comma-separated capacities this worker claims, a subset of "
            "'run', 'task', 'turn' and 'io'. A worker claiming 'run' or "
            "'task' must also claim 'io', the lane backend stops and run "
            "callbacks ride on."
        ),
        json_schema_extra={
            "control": "list",
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    worker_runs: int = Field(
        default=2,
        ge=0,
        description=(
            "How many workflow runs one worker executes at once. Every run, "
            "local or HPC, only launches and polls a compute backend job, so "
            "a server worker can afford more than one. 0 never claims runs."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    worker_tasks: int = Field(
        default=2,
        ge=0,
        description=(
            "How many short tasks (workflow clones, network reconciles) one "
            "worker executes at once. 0 never claims tasks."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    worker_turns: int = Field(
        default=4,
        ge=0,
        description=(
            "How many agent turns one worker executes at once. Turns run in "
            "the worker process and mostly wait on the model. 0 never claims "
            "turns."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    worker_io: int = Field(
        default=8,
        ge=0,
        description=(
            "How many short outbound I/O jobs (backend stops and run "
            "callbacks) one worker executes at once. They are sized apart "
            "from tasks so a stop never waits behind a clone. Must be above 0 "
            "on a worker that claims 'run' or 'task'."
        ),
        json_schema_extra={
            "scope": "both",
            "editable": "restart",
            "category": "Worker",
        },
    )

    sync_interval: float = Field(
        default=10.0,
        gt=0,
        description=(
            "Interval in seconds between background run-reconciliation cycles "
            "(the crash net that catches a run whose flow never got to report "
            "its own terminal status)"
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Runs",
        },
    )

    pixi_path: str = Field(
        default="pixi",
        description=(
            "Pixi executable the local compute backend and the assistant's "
            "snakemake dry run use in-process. A bare name is resolved via "
            "PATH; a full path bypasses PATH lookup."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    max_queue_age: int = Field(
        default=1800,
        ge=60,
        description=(
            "Maximum seconds a run may stay QUEUED before the reconcile loop "
            "fails the run with a 'no worker' reason"
        ),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    max_duration: int = Field(
        default=259200,
        ge=60,
        description=(
            "Maximum seconds a run may stay RUNNING before it is stopped and "
            "failed: the run's own supervisor stops it locally, the reconcile "
            "loop fails it"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    log_archive_window: int = Field(
        default=86400,
        ge=60,
        description=(
            "Seconds after a run settles that the log archive job keeps "
            "retrying an unavailable backend console. Past it the job archives "
            "the log it holds locally as partial, or marks the log lost"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    log_segment_seconds: int = Field(
        default=30,
        ge=5,
        description=(
            "Seconds between live console segments uploaded to the bucket "
            "while a run is live, once any output is pending"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    log_segment_bytes: int = Field(
        default=1048576,
        ge=4096,
        description=(
            "Pending console bytes that cut a live segment before "
            "`log_segment_seconds` elapses"
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    callback_url_allowed_domains: str = Field(
        default="",
        description=(
            "Comma-separated list of allowed domains for run callback URLs "
            "(e.g. hooks.myorg.dev,example.com). "
            "Callbacks are rejected unless the host matches. "
            "Empty disables callbacks entirely."
        ),
        json_schema_extra={
            "control": "list",
            "scope": "server",
            "editable": "live",
            "category": "Runs",
        },
    )

    token_grace: int = Field(
        default=3600,
        ge=0,
        description=("Seconds a run bearer token stays valid after its run finishes."),
        json_schema_extra={"scope": "server", "editable": "live", "category": "Runs"},
    )

    backends_file: str | None = Field(
        default=None,
        description=(
            "Path to a YAML file declaring compute backends. Defaults to "
            "backends.yaml under data_dir."
        ),
        json_schema_extra={"scope": "both", "editable": "live", "category": "Runs"},
    )

    exec_runtime: Literal["disabled", "unsafe-process", "microvm"] = Field(
        default="disabled",
        description=(
            "The runtime the exec host runs jobs and tool calls under, which "
            "this app expects it to report: 'disabled' refuses runs and tool "
            "calls, 'unsafe-process' runs them unconfined on the exec host, "
            "'microvm' runs each in an ephemeral microVM. Local mode always "
            "resolves to 'unsafe-process' (see resolved_exec_runtime)."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )

    local_enabled: bool = Field(
        default=True,
        description=(
            "Offer the exec-host as a run backend. Off keeps tool calls and "
            "dry runs on it but sends every run to a backends-file backend."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
            "label": "Local runs enabled",
        },
    )

    exec_host_url: str | None = Field(
        default=None,
        description=(
            "Base URL of the exec host that runs jobs and tool calls. "
            "Required in server mode when PYPSA_APP_RUNS_EXEC_RUNTIME is not "
            "'disabled'."
        ),
        json_schema_extra={
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )

    exec_host_secret: str | None = Field(
        default=None,
        description=(
            "Bearer secret the exec host requires; shared with it. "
            "Required whenever PYPSA_APP_RUNS_EXEC_HOST_URL is set."
        ),
        json_schema_extra={
            "secret": True,
            "scope": "server",
            "editable": "restart",
            "category": "Execution",
        },
    )

    def kinds(self) -> list[str]:
        """`worker_kinds` as a list of stripped names."""
        return [k.strip() for k in self.worker_kinds.split(",") if k.strip()]

    @model_validator(mode="after")
    def validate_worker_kinds(self) -> Self:
        unknown = sorted(set(self.kinds()) - set(WORKER_KIND_NAMES))
        if unknown or not self.kinds():
            msg = (
                f"{env_var('runs.worker_kinds')} {self.worker_kinds!r} must name "
                f"one or more of {', '.join(WORKER_KIND_NAMES)}"
            )
            raise ValueError(msg)
        # A worker with backend access (run or task) must also carry the
        # backend stops; a turns-only worker holds no cluster keys and skips io.
        backend_kinds = {"run", "task"} & set(self.kinds())
        if backend_kinds and "io" not in self.kinds():
            msg = (
                f"{env_var('runs.worker_kinds')} {self.worker_kinds!r} must "
                "include io when it claims run or task: backend stops ride on it"
            )
            raise ValueError(msg)
        if backend_kinds and self.worker_io == 0:
            msg = (
                f"{env_var('runs.worker_io')} must be above 0 on a worker that "
                "claims run or task: backend stops ride on it"
            )
            raise ValueError(msg)
        return self
