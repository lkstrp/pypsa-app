from _reports import Finding

from contextgraph import Job, Next, Spawn

node = Job(
    id="run",
    next=(Next("summarise"),),
    spawn=(Spawn("investigate", blocking=False, report=Finding),),
)
