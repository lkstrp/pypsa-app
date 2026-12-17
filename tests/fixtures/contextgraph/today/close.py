from contextgraph import Fields, Job


class Accepts(Fields):
    verdict: str
    run_id: str


class Report(Fields):
    verdict: str
    run_id: str


def close_study(verdict: str, run_id: str) -> None: ...


node = Job(id="close", accepts=Accepts, report=Report, run=close_study)
