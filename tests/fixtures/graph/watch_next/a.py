from _fields import Done, Many

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="a",
    entry=True,
    accepts=Many,
    next=(Next("b"), Next("c")),
    spawn=(Spawn("watch", blocking=False, report=Done),),
    description="Start here.",
)
