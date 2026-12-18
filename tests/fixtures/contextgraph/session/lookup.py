from _reports import Found

from contextgraph import Autonomous, Fields, Spawn


class Accepts(Fields):
    query: str


node = Autonomous(
    id="lookup",
    accepts=Accepts,
    report=Found,
    spawn=(Spawn("lookup", blocking=False, report=Found),),
)
