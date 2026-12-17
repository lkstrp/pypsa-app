from collections.abc import Mapping

from contextgraph import Facts, Job, Next, Spawn


def failed(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("result") == "failed"


def ok(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("result") == "ok"


node = Job(
    id="run",
    writes=("result",),
    next=(Next("run", when=failed), Next("summarise", when=ok)),
    spawn=(Spawn("lookup", blocking=False),),
)
