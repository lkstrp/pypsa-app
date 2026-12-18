from contextgraph import Fields


class Finding(Fields):
    dataset: str
    usable: bool


class RunReport(Fields):
    summary: str
