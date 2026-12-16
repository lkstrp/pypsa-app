from contextgraph import Fields, Job


class Accepts(Fields):
    bundle_hash: str


class Report(Fields):
    run_id: str
    verdict: str


def dispatch_study_run(bundle_hash: str) -> None: ...


node = Job(id="study_run", accepts=Accepts, report=Report, tools=(dispatch_study_run,))
