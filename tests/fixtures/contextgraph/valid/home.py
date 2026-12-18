from _reports import Finding

from contextgraph import Facts, Interactive, Next, Spawn, StepView


def has_study(view: StepView, facts: Facts) -> bool:
    return "study_type" in view.values


node = Interactive(
    id="home",
    entry=True,
    writes=("study_type",),
    next=(Next("home"), Next("plan", when=has_study)),
    spawn=(Spawn("investigate", blocking=False, report=Finding),),
)
