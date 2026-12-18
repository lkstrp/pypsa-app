from _reports import Approval, Summary

from contextgraph import Fields, Interactive, Next, Spawn


class Accepts(Fields):
    study_type: str


node = Interactive(
    id="plan",
    accepts=Accepts,
    next=(Next("home"),),
    spawn=(
        Spawn("run", blocking=True, report=Summary),
        Spawn("confirm", blocking=True, report=Approval),
    ),
)
