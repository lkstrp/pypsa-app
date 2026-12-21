from _fields import Done, Many

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="b",
    accepts=Many,
    next=(Next("a"),),
    spawn=(Spawn("watch", blocking=False, report=Done),),
    description="Takes every open watch.",
)
