from _conditions import is_ready, specs_settled, verified
from _reports import Count, Verdict

from contextgraph import Interactive, Next, Spawn

node = Interactive(
    id="home",
    entry=True,
    facts=("ready",),
    writes=("draft",),
    next=(
        Next("home", when=specs_settled),
        Next("ship", when=is_ready),
        Next("wrap", when=verified),
    ),
    spawn=(
        Spawn("check", blocking=True, report=Verdict),
        Spawn("scan", blocking=False, report=Count),
    ),
)
