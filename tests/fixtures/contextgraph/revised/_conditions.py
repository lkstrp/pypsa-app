from contextgraph import CallStatus, Facts, StepView


def specs_settled(view: StepView, facts: Facts) -> bool:
    return view.values.get("specs") == "settled"


def is_ready(view: StepView, facts: Facts) -> bool:
    return facts["ready"] is True


def reads_undeclared(view: StepView, facts: Facts) -> bool:
    return facts["secret"] is True


def verified(view: StepView, facts: Facts) -> bool:
    call = view.calls.get("check")
    return (
        call is not None
        and call.status is CallStatus.DONE
        and call.fields.get("verdict") == "ok"
    )
