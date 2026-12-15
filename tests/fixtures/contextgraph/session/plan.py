from contextgraph import Fields, Interactive, Next, Spawn


class Accepts(Fields):
    study_type: str


node = Interactive(
    id="plan",
    accepts=Accepts,
    next=(Next("home"),),
    spawn=(Spawn("run", blocking=True), Spawn("confirm", blocking=True)),
)
