from contextgraph import Fields


class Verdict(Fields):
    verdict: str
    detail: str = ""


class Count(Fields):
    count: int
