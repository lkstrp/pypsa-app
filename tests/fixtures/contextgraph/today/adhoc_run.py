from _reports import AdhocResult

from contextgraph import Fields, Job


class Accepts(Fields):
    configfile: str


def watch_adhoc_run(job) -> None:
    """Report the run's result once a wake event has arrived; do nothing before."""
    if not job.events:
        return
    wake = job.events[-1]
    job.report({"run_id": wake["run_id"], "status": wake["status"]})


node = Job(id="adhoc_run", accepts=Accepts, report=AdhocResult, run=watch_adhoc_run)
