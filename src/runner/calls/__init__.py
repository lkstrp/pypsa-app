"""runner's per-call execution shape: ephemeral, one call, one executor.

The counterpart of the per-job transports (`runner._transports`): one command or
script runs under an `Executor` built by `build_runtime`, with no state
surviving the call. This package is the public door; the underscore modules
behind it are private.
"""

from runner.calls._budget import BudgetedExecutor, TurnBudget
from runner.calls._call import Call, ExecResult, JobClass, collect, dropped_at
from runner.calls._envstore import (
    DEADLINE_GRACE,
    DEFAULT_INSTALL_TIMEOUT,
    POLL_INTERVAL,
    READY_TOUCH_INTERVAL,
    DisabledEnvs,
    EnvRef,
    EnvStore,
    EnvSurface,
)
from runner.calls._executor import (
    DRAIN_TIMEOUT,
    STREAM_LINE_CAP,
    Executor,
    LocalExecutor,
    decode_capped,
)
from runner.calls._locks import LEASES, WorkdirLocks
from runner.calls._policy import LIVE_WRITABLE_DIRS, MountPolicy
from runner.calls._runtime import (
    CallSurface,
    ExecRuntime,
    Runtime,
    RuntimeHealth,
    build_runtime,
)
from runner.calls._see_out import see_out

__all__ = [
    "DEADLINE_GRACE",
    "DEFAULT_INSTALL_TIMEOUT",
    "DRAIN_TIMEOUT",
    "LEASES",
    "LIVE_WRITABLE_DIRS",
    "POLL_INTERVAL",
    "READY_TOUCH_INTERVAL",
    "STREAM_LINE_CAP",
    "BudgetedExecutor",
    "Call",
    "CallSurface",
    "DisabledEnvs",
    "EnvRef",
    "EnvStore",
    "EnvSurface",
    "ExecResult",
    "ExecRuntime",
    "Executor",
    "JobClass",
    "LocalExecutor",
    "MountPolicy",
    "Runtime",
    "RuntimeHealth",
    "TurnBudget",
    "WorkdirLocks",
    "build_runtime",
    "collect",
    "decode_capped",
    "dropped_at",
    "see_out",
]
