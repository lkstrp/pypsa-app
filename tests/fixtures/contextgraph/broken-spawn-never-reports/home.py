from contextgraph import Fields, Interactive, Next, Spawn


class Expected(Fields):
    found: str


node = Interactive(
    id="home",
    entry=True,
    next=(Next("home"),),
    spawn=(Spawn("side", blocking=False, report=Expected),),
)
