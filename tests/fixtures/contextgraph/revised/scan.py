from contextgraph import Fields, Job


class Report(Fields):
    count: int


node = Job(id="scan", report=Report)
