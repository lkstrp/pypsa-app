from _reports import AdhocResult

from contextgraph import Fields, Job


class Accepts(Fields):
    configfile: str


def dispatch_adhoc_run(configfile: str) -> None: ...


node = Job(id="adhoc_run", accepts=Accepts, report=AdhocResult, run=dispatch_adhoc_run)
