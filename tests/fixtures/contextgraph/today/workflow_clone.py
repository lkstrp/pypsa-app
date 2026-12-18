from _reports import Checkout

from contextgraph import Job


def dispatch_clone(url: str) -> None: ...


node = Job(id="workflow_clone", report=Checkout, run=dispatch_clone)
