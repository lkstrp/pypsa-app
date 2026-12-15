from contextgraph import Autonomous, Fields, Spawn


class Report(Fields):
    summary: str


node = Autonomous(
    id="summarise", report=Report, spawn=(Spawn("confirm", blocking=True),)
)
