from contextgraph import Autonomous, Fields


class Report(Fields):
    summary: str


node = Autonomous(id="summarise", report=Report)
