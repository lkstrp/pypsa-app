from contextgraph import Fields, Job


class Accepts(Fields):
    configfile: str


class Report(Fields):
    run_id: str
    status: str


def dispatch_adhoc_run(configfile: str) -> None: ...


node = Job(id="adhoc_run", accepts=Accepts, report=Report, tools=(dispatch_adhoc_run,))
