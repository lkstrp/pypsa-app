from collections.abc import Mapping

from contextgraph import Facts, Interactive, Next, Spawn


def has_study(scope: Mapping[str, object], facts: Facts) -> bool:
    return "study_type" in scope


node = Interactive(
    id="home",
    entry=True,
    writes=("study_type",),
    next=(Next("home"), Next("plan", when=has_study)),
    spawn=(Spawn("investigate", blocking=False),),
)
