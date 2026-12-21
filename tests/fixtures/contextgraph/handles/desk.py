from _reports import Counted, Fetched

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


class DeskIn(Fields):
    fetch: Handle[Fetched] | None = None
    refetch: Handle[Fetched] | None = None
    tally: Handle[Counted] | None = None
    watch: tuple[Handle[Fetched], ...] = ()


def fetch_ok(view: StepView, facts: Facts) -> bool:
    call = view.calls.get("fetch")
    return (
        call is not None
        and call.status is CallStatus.DONE
        and call.fields.get("text") == "ok"
    )


def fetch_lost(view: StepView, facts: Facts) -> bool:
    call = view.calls.get("fetch")
    return call is not None and call.status in (
        CallStatus.FAILED,
        CallStatus.CANCELLED,
    )


node = Interactive(
    id="desk",
    entry=True,
    accepts=DeskIn,
    next=(Next("desk"), Next("wrap", when=fetch_ok)),
    spawn=(
        Spawn("fetch", blocking=False, report=Fetched),
        Spawn("tally", blocking=False, report=Counted),
        Spawn("probe", blocking=True, report=Fetched, when=fetch_lost),
    ),
)
