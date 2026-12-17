from collections.abc import Mapping

from contextgraph import Facts, Interactive, Next, Spawn


def run_failed(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("run_status") == "failed"


def run_config(scope: Mapping[str, object], configfile: str) -> str:
    """Refuse until the workflow clone has put its checkout into scope."""
    if "checkout" not in scope:
        return "refused: the workflow is not cloned yet"
    return f"running {configfile}"


node = Interactive(
    id="chat",
    entry=True,
    reads=("run_status",),
    tools=(run_config,),
    next=(Next("chat"),),
    spawn=(
        Spawn(
            "scoping",
            blocking=True,
            into={"verdict": "study_verdict", "run_id": "study_run_id"},
        ),
        Spawn("adhoc_run", blocking=False, into={"status": "run_status"}),
        Spawn("workflow_clone", blocking=False, into={"path": "checkout"}),
        Spawn("diagnosis", blocking=True, when=run_failed),
    ),
)
