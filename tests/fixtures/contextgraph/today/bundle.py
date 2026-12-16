from collections.abc import Mapping

from contextgraph import Fields, Interactive, Next, Spawn

REQUIRED = ("horizon", "region", "scenario")
MAX_ATTEMPTS = 2


class Resubmit(Fields):
    prior_run_id: str | None = None


def specs_settled(scope: Mapping[str, object]) -> bool:
    specs = scope.get("specs")
    return isinstance(specs, dict) and all(key in specs for key in REQUIRED)


def specs_unsettled(scope: Mapping[str, object]) -> bool:
    return not specs_settled(scope)


def has_verdict(scope: Mapping[str, object]) -> bool:
    return scope.get("verdict") is not None


def has_bundle(scope: Mapping[str, object]) -> bool:
    return scope.get("bundle_hash") is not None


def submit_ready(scope: Mapping[str, object]) -> bool:
    attempts = scope.get("attempts", 0)
    return (
        specs_settled(scope)
        and has_bundle(scope)
        and scope.get("review_hash") == scope.get("bundle_hash")
        and scope.get("review_passed") is True
        and isinstance(attempts, int)
        and attempts < MAX_ATTEMPTS
    )


def write_bundle() -> None: ...


def check_study(run_id: str) -> None: ...


def drop_spec(key: str) -> None: ...


node = Interactive(
    id="bundle",
    accepts=Resubmit,
    reads=("specs",),
    writes=(
        "specs",
        "bundle_hash",
        "review_hash",
        "review_passed",
        "verdict",
        "run_id",
        "attempts",
    ),
    tools=(write_bundle, check_study, drop_spec),
    next=(
        Next("scoping", when=specs_unsettled),
        Next("findings", when=has_verdict),
    ),
    spawn=(
        Spawn("bundle_review", blocking=True, when=has_bundle),
        Spawn("study_run", blocking=True, when=submit_ready),
    ),
)
