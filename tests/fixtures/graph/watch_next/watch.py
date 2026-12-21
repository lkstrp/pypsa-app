from _fields import Brief, Done

from contextgraph import Job


def run(job) -> None:
    return None


node = Job(id="watch", accepts=Brief, report=Done, run=run)
