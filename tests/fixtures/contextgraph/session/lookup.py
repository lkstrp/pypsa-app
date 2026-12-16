from contextgraph import Autonomous, Fields, Spawn


class Accepts(Fields):
    query: str


class Report(Fields):
    found: str


node = Autonomous(
    id="lookup",
    accepts=Accepts,
    report=Report,
    spawn=(Spawn("lookup", blocking=False),),
)
