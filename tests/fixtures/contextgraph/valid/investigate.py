from contextgraph import Autonomous, Fields


class Finding(Fields):
    dataset: str
    usable: bool


node = Autonomous(id="investigate", report=Finding)
