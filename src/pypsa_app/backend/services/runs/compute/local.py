"""The one `LocalExec` the app builds in local mode from its settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.observability.health import Check, unconfined
from pypsa_app.backend.workdir.paths import pixi_store_dir
from runner import LocalExec, subprocess_env
from runner.calls import TurnBudget
from runner.pixi import PixiLayout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pypsa_app.backend.settings import Settings


def build_local_exec(
    settings: Settings, environ: Mapping[str, str] | None = None
) -> LocalExec:
    """Return a `LocalExec` over `environ` filtered by `subprocess_env`."""
    return LocalExec(
        env=subprocess_env(environ),
        budget=TurnBudget(
            settings.agent.tool_call_budget,
            settings.agent.exec_timeout,
            settings.agent.turn_timeout,
            settings.agent.exec_output_cap,
        ),
        pixi_path=settings.runs.pixi_path,
        pixi=PixiLayout.from_root(str(pixi_store_dir())),
    )


class LocalExecutorProbe:
    """`/health` probe reporting how confined the local executor is."""

    name = "local_executor"

    def __init__(self, current: Callable[[], LocalExec]) -> None:
        self._current = current

    async def check(self) -> Check:
        confinement = self._current().confinement
        if confinement == "none":
            return unconfined("no sandbox")
        msg = f"unknown confinement {confinement!r}"
        raise ValueError(msg)
