from contextgraph import Autonomous, Fields


class Report(Fields):
    found: str


node = Autonomous(id="side", report=Report)
