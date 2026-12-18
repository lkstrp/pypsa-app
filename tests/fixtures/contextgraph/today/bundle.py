from _conditions import MAX_ATTEMPTS, specs_incomplete, specs_settled
from _reports import Checkout, ReviewResult, RunResult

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


class BundleIn(Fields):
    topic: str
    specs: dict[str, str]
    attempts: int = 0
    prior_run_id: str | None = None
    clone: Handle[Checkout] | None = None


def has_verdict(view: StepView, facts: Facts) -> bool:
    call = view.calls.get("study_run")
    return call is not None and call.status is CallStatus.DONE


def has_bundle(view: StepView, facts: Facts) -> bool:
    return facts["bundle_hash"] is not None


def submit_ready(view: StepView, facts: Facts) -> bool:
    review = view.calls.get("bundle_review")
    attempts = view.received.get("attempts", 0)
    return (
        specs_settled(view, facts)
        and review is not None
        and review.status is CallStatus.DONE
        and review.fields.get("bundle_hash") == facts["bundle_hash"]
        and review.fields.get("blocking_findings") == 0
        and view.values.get("submit_answer") == "submit"
        and isinstance(attempts, int)
        and attempts < MAX_ATTEMPTS
    )


def write_bundle() -> None: ...


def check_study(run_id: str) -> None: ...


def drop_spec(key: str) -> None: ...


def ask_submit(answer: str) -> str:
    """Ask the user to Submit or Not yet, and record the answer as `submit_answer`."""
    return answer


node = Interactive(
    id="bundle",
    accepts=BundleIn,
    facts=("bundle_hash",),
    writes=("specs", "submit_answer"),
    tools=(write_bundle, check_study, drop_spec, ask_submit),
    next=(
        Next("scoping", when=specs_incomplete),
        Next("findings", when=has_verdict),
    ),
    spawn=(
        Spawn("bundle_review", blocking=True, report=ReviewResult, when=has_bundle),
        Spawn("study_run", blocking=True, report=RunResult, when=submit_ready),
    ),
)
