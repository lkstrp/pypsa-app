from contextgraph import Autonomous, Fields


class Other(Fields):
    other: str


node = Autonomous(id="side", report=Other)
