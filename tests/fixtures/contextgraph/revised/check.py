from contextgraph import Autonomous, Fields


class Report(Fields):
    verdict: str
    detail: str = ""


node = Autonomous(id="check", report=Report)
