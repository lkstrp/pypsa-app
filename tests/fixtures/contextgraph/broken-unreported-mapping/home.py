from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="home",
    entry=True,
    next=(Next("home"),),
    spawn=(Spawn("side", blocking=False, into={"missing": "k"}),),
)
