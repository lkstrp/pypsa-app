"""The kind interface: what a backend kind declares and does."""
# ruff: noqa: ARG002 the base no-ops keep the full signature a kind overrides

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ComputeBackendRow, Meter, Run, RunJobCauseClass
    from pypsa_app.backend.services.runs.compute import ComputeBackend


class BackendSpec(Protocol):
    """What the backend sync reads off the settings model of any kind."""

    @property
    def name(self) -> str: ...

    @property
    def type(self) -> str: ...


class UsageSource(enum.StrEnum):
    """Where a run's usage samples come from."""

    VM = "vm"
    BACKEND = "backend"


@dataclass(frozen=True)
class Caps:
    """What a kind can do, so callers ask instead of comparing names."""

    # Has a remote cache the hub site sweep prunes.
    remote_cache: bool = False
    # Appears in the backends file.
    file_configured: bool = False
    # Is the default backend when the request names none and no file entry is.
    implicit_default: bool = False
    # An unrestricted backend stays open to unlisted members under open sign-up.
    open_to_signups: bool = False


@dataclass(frozen=True)
class MeterSpec:
    """How a run on a backend is metered, without the price."""

    meter: Meter
    resource: str
    usage_source: UsageSource
    slow_usage: bool = False


@dataclass(frozen=True)
class KindCause:
    """A kind's reading of a failed run's log and exit info.

    `kill_line` is the log's last kill line, `verdict_line` the exit info's
    account of the end. `override` outranks the generic patterns, `fallback`
    applies when none match.
    """

    kill_line: str | None = None
    verdict_line: str | None = None
    override: RunJobCauseClass | None = None
    fallback: RunJobCauseClass | None = None


class BackendKind(ABC):
    """One kind of compute backend."""

    name: ClassVar[str]
    spec: ClassVar[type[BaseModel]]
    caps: ClassVar[Caps]

    @abstractmethod
    def build(
        self, row: ComputeBackendRow, spec: Any, project_id: uuid.UUID
    ) -> ComputeBackend:
        """Return the `ComputeBackend` for `row`, configured by `spec`."""

    def meter(self, row: ComputeBackendRow) -> MeterSpec:
        """How a run on `row` is metered. The default bills exec time."""
        from pypsa_app.backend.models import Meter  # noqa: PLC0415 cycle

        return MeterSpec(meter=Meter.EXEC, resource="run", usage_source=UsageSource.VM)

    def sweep(
        self,
        spec: Any,
        project_ids: Sequence[uuid.UUID],
        plan: Any,
        now: float | None,
    ) -> tuple[int, str | None]:
        """Prune the kind's remote cache: (objects removed, error). No-op."""
        return 0, None

    def on_orphan(self, db: Session, run: Run) -> bool:
        """Settle a run left on an inactive row, True when it won. No-op."""
        return False

    def builtin_spec(self) -> BackendSpec | None:
        """Return the sentinel spec of a non-file kind, None when off."""
        return None

    def classify_failure(self, log: str, exit_info: Any) -> KindCause:
        """Return the kind's reading of a failed run's log. No-op."""
        return KindCause()
