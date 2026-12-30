"""The in-process local kind."""
# ruff: noqa: ARG002 `build` takes the row and spec every kind receives

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.services.runs.compute.kinds.base import BackendKind, Caps

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ComputeBackendRow, Run
    from pypsa_app.backend.services.runs.compute import ComputeBackend

# Reserved for the in-process local sentinel backend. A file entry can never
# claim it.
RESERVED_LOCAL_NAME = "local"


class LocalBackendSpec(BaseModel):
    """The in-process sentinel backend.

    `load_backends_file` rejects the name, so it never comes from the file.
    It exists so the lifespan can hand this sentinel to the same sync
    function that upserts file-configured backends.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = RESERVED_LOCAL_NAME
    type: Literal["local"] = "local"


class LocalKind(BackendKind):
    name: ClassVar[str] = "local"
    spec: ClassVar[type[BaseModel]] = LocalBackendSpec
    # Open sign-up is refused unless this runtime confines the code it runs.
    caps: ClassVar[Caps] = Caps(
        file_configured=False, implicit_default=True, open_to_signups=True
    )

    def build(
        self, row: ComputeBackendRow, spec: LocalBackendSpec, project_id: uuid.UUID
    ) -> ComputeBackend:
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415 cycle
            ComputeAdapter,
        )

        return ComputeAdapter.from_settings(local_runtime="unsafe-process")

    def builtin_spec(self) -> LocalBackendSpec | None:
        from pypsa_app.backend.settings import settings  # noqa: PLC0415 cycle

        return LocalBackendSpec() if settings.local_backend_enabled else None

    def on_orphan(self, db: Session, run: Run) -> bool:
        from pypsa_app.backend.models import RunStatus  # noqa: PLC0415 cycle
        from pypsa_app.backend.services.runs.status import (  # noqa: PLC0415 cycle
            REASON_LOCAL_BACKEND_OFF,
            transition,
        )

        return transition(db, run.id, RunStatus.FAILED, reason=REASON_LOCAL_BACKEND_OFF)
