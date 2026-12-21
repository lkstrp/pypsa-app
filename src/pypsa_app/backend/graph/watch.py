"""The watch node: a job that stands for one armed run monitor until it wakes."""

from contextgraph import Job
from pypsa_app.backend.graph._watch import WatchBrief, WatchReport, watch_run

node = Job(id="watch", accepts=WatchBrief, report=WatchReport, run=watch_run)
