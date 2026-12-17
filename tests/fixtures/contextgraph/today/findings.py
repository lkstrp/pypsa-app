from collections.abc import Mapping

from _conditions import MAX_ATTEMPTS

from contextgraph import Facts, Interactive, Next, Spawn


def failed(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("verdict") == "fail"


def passed(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("verdict") == "pass"


def may_resubmit(scope: Mapping[str, object], facts: Facts) -> bool:
    attempts = scope.get("attempts", 0)
    return (
        failed(scope, facts) and isinstance(attempts, int) and attempts < MAX_ATTEMPTS
    )


def may_close(scope: Mapping[str, object], facts: Facts) -> bool:
    return passed(scope, facts) and facts["verify_network_ready"] is True


def read_results(run_id: str) -> None: ...


node = Interactive(
    id="findings",
    facts=("verify_network_ready",),
    reads=("verdict", "attempts", "run_id"),
    tools=(read_results,),
    next=(Next("bundle", when=may_resubmit), Next("close", when=may_close)),
    spawn=(Spawn("diagnosis", blocking=True, when=failed),),
)
