from collections.abc import Mapping

from contextgraph import Interactive, Next, Spawn

MAX_ATTEMPTS = 2


def failed(scope: Mapping[str, object]) -> bool:
    return scope.get("verdict") == "fail"


def passed(scope: Mapping[str, object]) -> bool:
    return scope.get("verdict") == "pass"


def may_resubmit(scope: Mapping[str, object]) -> bool:
    attempts = scope.get("attempts", 0)
    return failed(scope) and isinstance(attempts, int) and attempts < MAX_ATTEMPTS


def read_results(run_id: str) -> None: ...


node = Interactive(
    id="findings",
    reads=("verdict", "attempts", "run_id"),
    tools=(read_results,),
    next=(Next("bundle", when=may_resubmit), Next("chat", when=passed)),
    spawn=(Spawn("diagnosis", blocking=True, when=failed),),
)
