from _conditions import MAX_ATTEMPTS
from _reports import Checkout, Diagnosis

from contextgraph import (
    Facts,
    Fields,
    Handle,
    Interactive,
    Next,
    Spawn,
    StepView,
)


class FindingsIn(Fields):
    verdict: str
    run_id: str
    attempts: int
    topic: str
    specs: dict[str, str]
    clone: Handle[Checkout] | None = None


def failed(view: StepView, facts: Facts) -> bool:
    return view.received.get("verdict") == "fail"


def passed(view: StepView, facts: Facts) -> bool:
    return view.received.get("verdict") == "pass"


def may_resubmit(view: StepView, facts: Facts) -> bool:
    attempts = view.received.get("attempts", 0)
    return (
        failed(view, facts)
        and isinstance(attempts, int)
        and attempts + 1 < MAX_ATTEMPTS
    )


def may_close(view: StepView, facts: Facts) -> bool:
    return passed(view, facts) and facts["verify_network_ready"] is True


def read_results(run_id: str) -> None: ...


node = Interactive(
    id="findings",
    accepts=FindingsIn,
    facts=("verify_network_ready",),
    tools=(read_results,),
    next=(Next("bundle", when=may_resubmit), Next("close", when=may_close)),
    spawn=(Spawn("diagnosis", blocking=True, report=Diagnosis, when=failed),),
)
