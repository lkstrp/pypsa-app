from collections.abc import Mapping

from _conditions import MAX_ATTEMPTS, specs_settled, specs_unsettled

from contextgraph import Facts, Fields, Interactive, Next, Spawn


class Resubmit(Fields):
    prior_run_id: str | None = None


def has_verdict(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("verdict") is not None


def has_bundle(scope: Mapping[str, object], facts: Facts) -> bool:
    return facts["bundle_hash"] is not None


def submit_ready(scope: Mapping[str, object], facts: Facts) -> bool:
    attempts = scope.get("attempts", 0)
    return (
        specs_settled(scope, facts)
        and scope.get("review_hash") == facts["bundle_hash"]
        and scope.get("review_findings") == 0
        and scope.get("submit_answer") == "submit"
        and isinstance(attempts, int)
        and attempts < MAX_ATTEMPTS
    )


def write_bundle() -> None: ...


def check_study(run_id: str) -> None: ...


def drop_spec(key: str) -> None: ...


def ask_submit(answer: str) -> str:
    """Ask the user to Submit or Not yet, and write the answer into `submit_answer`."""
    return answer


node = Interactive(
    id="bundle",
    accepts=Resubmit,
    facts=("bundle_hash",),
    reads=("specs", "review_hash", "review_findings"),
    writes=(
        "specs",
        "attempts",
        "submit_answer",
        "verdict",
        "run_id",
        "review_hash",
        "review_findings",
    ),
    tools=(write_bundle, check_study, drop_spec, ask_submit),
    next=(
        Next("scoping", when=specs_unsettled),
        Next("findings", when=has_verdict),
    ),
    spawn=(
        Spawn(
            "bundle_review",
            blocking=True,
            when=has_bundle,
            into={"bundle_hash": "review_hash", "blocking_findings": "review_findings"},
        ),
        Spawn(
            "study_run",
            blocking=True,
            when=submit_ready,
            into={"run_id": "run_id", "verdict": "verdict"},
        ),
    ),
)
