from _reports import Answer, Brief

from contextgraph import Autonomous, Tier

node = Autonomous(
    id="helper",
    tier=Tier.FAST,
    accepts=Brief,
    report=Answer,
    tools=("look",),
    writes=("seen",),
    description="Looks a topic up and reports what it found.",
)
