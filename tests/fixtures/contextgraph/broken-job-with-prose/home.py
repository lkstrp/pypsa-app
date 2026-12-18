from _reports import Done

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="home",
    entry=True,
    next=(Next("home"),),
    spawn=(Spawn("work", blocking=True, report=Done),),
)
