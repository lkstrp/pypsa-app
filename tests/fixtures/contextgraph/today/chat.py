from _reports import AdhocResult, Checkout, Diagnosis, StudyResult

from contextgraph import (
    CallStatus,
    Facts,
    Fields,
    Handle,
    Interactive,
    Next,
    Spawn,
    StepView,
)


class ChatIn(Fields):
    run: Handle[AdhocResult] | None = None
    clone: Handle[Checkout] | None = None


def run_failed(view: StepView, facts: Facts) -> bool:
    call = view.calls.get("adhoc_run")
    if call is None:
        return False
    return call.status is CallStatus.FAILED or (
        call.status is CallStatus.DONE and call.fields.get("status") == "failed"
    )


def run_config(view: StepView, configfile: str) -> str:
    """Refuse until the workflow clone has delivered its checkout."""
    clone = view.calls.get("workflow_clone")
    if clone is None or clone.status is not CallStatus.DONE:
        return "refused: the workflow is not cloned yet"
    return f"running {configfile}"


node = Interactive(
    id="chat",
    entry=True,
    accepts=ChatIn,
    tools=(run_config,),
    next=(Next("chat"),),
    spawn=(
        Spawn("scoping", blocking=True, report=StudyResult),
        Spawn("adhoc_run", blocking=False, report=AdhocResult),
        Spawn("workflow_clone", blocking=False, report=Checkout),
        Spawn("diagnosis", blocking=True, report=Diagnosis, when=run_failed),
    ),
)
