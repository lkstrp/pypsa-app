from contextgraph import Fields, Job


class Report(Fields):
    path: str


def dispatch_clone(url: str) -> None: ...


node = Job(id="workflow_clone", report=Report, tools=(dispatch_clone,))
