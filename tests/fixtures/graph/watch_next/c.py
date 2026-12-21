from _fields import Done, One

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="c",
    accepts=One,
    next=(Next("a"),),
    spawn=(Spawn("watch", blocking=False, report=Done),),
    description="Takes the newest watch.",
)
