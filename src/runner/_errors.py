"""The errors runner raises to the app and over the exec-host wire.

A leaf: it imports nothing from `runner`, so the app can import it without
loading a transport, the VM SDK or the exec host. The exec host owns the
mapping from these classes to HTTP bodies (`exechost/_wire.py`).
"""


class TransportError(RuntimeError):
    """A transport-level failure, connection, timeout, or remote-side error.

    `Transport.run` reports a command that ran and exited non-zero as a
    `CommandResult`, not this. An ssh or rsync helper run with `check=True`
    does raise it on a non-zero exit.
    """


class HostUnreachableError(TransportError):
    """No connection to the exec host was made, so it never saw the request."""


class ConnectionLost(TransportError):  # noqa: N818 a kind of TransportError
    """The connection to the cluster failed or timed out."""


class JobNotFoundError(LookupError):
    """No control directory exists for this job id in this workdir."""


class LaunchError(RuntimeError):
    """A run failed to launch."""


class FolderSendError(RuntimeError):
    """The project folder cannot be sent as it is, the message tells the user why."""


class DeliveryHeld(RuntimeError):  # noqa: N818 an outcome to act on
    """A run's files could not be brought back yet, `note` says why."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


class DeliveryLost(RuntimeError):  # noqa: N818 an outcome to act on
    """Nothing is left to bring back of a run's files, `note` says why."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


class LocalRunsDisabledError(RuntimeError):
    """`local_runtime` is `disabled`.

    Runs are refused outright rather than launched unconfined.
    """


class WorkdirBusyError(RuntimeError):
    """Another job's control directory in the same workdir is `running` or `queued`.

    One workdir is one git checkout, so `create` refuses a second concurrent run.
    """


class RunnerBusyError(RuntimeError):
    """Every run VM slot this backend is configured for is already held.

    Raised by the microVM transport when `max_vms` VMs are already live. The
    exec host answers 503 and the run flow keeps polling `create` until a slot
    frees.
    """

    def __init__(
        self, message: str = "All run VM slots on this backend are busy"
    ) -> None:
        super().__init__(message)


class VmHostError(RuntimeError):
    """This host cannot run a microVM. The message names which check failed."""


class VmImageError(RuntimeError):
    """The configured guest image could not be resolved or booted."""


class RuntimeUnavailableError(RuntimeError):
    """The configured runtime cannot be started; the message names why."""


class ExecutorError(Exception):
    """Base error the executor seam raises; `detail` is model-facing text."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ExecBudgetError(ExecutorError):
    """A call was refused because the turn's exec budget is spent."""


class VmBusyError(ExecutorError):
    """Admission could not get a VM slot within the configured wait.

    The exec host raises it when a call waits out the cap.
    """


class VmStartError(ExecutorError):
    """A VM failed to start; the exec host raises it."""


class WorkdirReadonlyError(ExecutorError):
    """The workdir is read-only (a run is live) and the call cannot be confined.

    The exec host raises it.
    """


class PathOutsideRootError(ExecutorError):
    """A caller-supplied path is relative or outside the directory it is confined to."""


class NoLockfileError(ExecutorError):
    """The workdir has no `pixi.lock` to install from."""


class EnvInstallError(ExecutorError):
    """The environment could not be installed."""


class EnvBusyError(EnvInstallError):
    """Another install holds or took the environment; transient."""
