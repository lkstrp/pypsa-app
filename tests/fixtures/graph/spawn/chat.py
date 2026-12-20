from _reports import Answer

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="chat",
    entry=True,
    next=(Next("chat"),),
    description="Plain conversation.",
    spawn=(Spawn("helper", blocking=True, report=Answer),),
)
