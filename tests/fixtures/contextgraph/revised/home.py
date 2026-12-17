from _conditions import is_ready, specs_settled, verified

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="home",
    entry=True,
    facts=("ready",),
    reads=("verdict", "tally"),
    writes=("draft",),
    next=(
        Next("home", when=specs_settled),
        Next("ship", when=is_ready),
        Next("wrap", when=verified),
    ),
    spawn=(
        Spawn("check", blocking=True, into={"verdict": "verdict"}),
        Spawn("scan", blocking=False, into={"count": "tally"}),
    ),
)
