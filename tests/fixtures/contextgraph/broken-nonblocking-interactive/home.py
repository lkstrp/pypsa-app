from _reports import Answer

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="home",
    entry=True,
    next=(Next("home"),),
    spawn=(Spawn("ask", blocking=False, report=Answer),),
)
