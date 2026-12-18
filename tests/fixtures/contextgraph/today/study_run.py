from _reports import RunResult

from contextgraph import Fields, Job


class Accepts(Fields):
    bundle_hash: str


def dispatch_study_run(bundle_hash: str) -> None: ...


node = Job(id="study_run", accepts=Accepts, report=RunResult, run=dispatch_study_run)
