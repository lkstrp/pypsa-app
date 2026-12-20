"""The study_scope node: scope the user's case into settled specs."""

from contextgraph import Interactive, Next, Tier
from pypsa_app.backend.graph._study import StudyStart, specs_ready

node = Interactive(
    id="study_scope",
    entry=True,
    tier=Tier.STANDARD,
    accepts=StudyStart,
    facts=("specs_ready",),
    next=(Next("study_bundle", when=specs_ready), Next("chat")),
    description=(
        "Scopes the user's own case into settled specs, the first stage of a "
        "study. Take it once the user confirms they want their case modelled, "
        "or to resume an open study. Pass the picked topic and one paragraph "
        "on what is settled."
    ),
    tools=(
        "study_specs",
        "knowledge",
        "policy",
        "reports",
        "networks",
        "stage",
        "feedback",
    ),
)
