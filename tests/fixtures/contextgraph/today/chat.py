from collections.abc import Mapping

from contextgraph import Interactive, Next, Spawn


def run_failed(scope: Mapping[str, object]) -> bool:
    return scope.get("run_status") == "failed"


def run_config(configfile: str) -> None: ...


def clone_workflow(url: str) -> None: ...


node = Interactive(
    id="chat",
    entry=True,
    writes=("run_status",),
    tools=(run_config, clone_workflow),
    next=(Next("scoping"),),
    spawn=(
        Spawn("adhoc_run", blocking=False),
        Spawn("workflow_clone", blocking=False),
        Spawn("diagnosis", blocking=True, when=run_failed),
    ),
)
