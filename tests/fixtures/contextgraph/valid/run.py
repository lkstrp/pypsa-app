from contextgraph import Job, Next, Spawn

node = Job(
    id="run",
    reads=("plan",),
    next=(Next("summarise"),),
    spawn=(Spawn("investigate", blocking=False),),
)
