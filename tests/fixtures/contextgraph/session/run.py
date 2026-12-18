from _reports import Found

from contextgraph import Facts, Job, Next, Spawn, StepView


def failed(view: StepView, facts: Facts) -> bool:
    return view.values.get("result") == "failed"


def ok(view: StepView, facts: Facts) -> bool:
    return view.values.get("result") == "ok"


node = Job(
    id="run",
    writes=("result",),
    next=(Next("run", when=failed), Next("summarise", when=ok)),
    spawn=(Spawn("lookup", blocking=False, report=Found),),
)
