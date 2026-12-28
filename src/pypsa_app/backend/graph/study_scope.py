"""The study_scope node: scope the user's case into settled specs."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._study import StudyStart, bundle_ready, change_ready
from pypsa_app.backend.graph._watch import WatchReport

node = Interactive(
    id="study_scope",
    title="Scope",
    tier=Tier.STANDARD,
    accepts=StudyStart,
    facts=("specs_ready", "study_controls", "exec_available"),
    next=(
        Next("study_change", when=change_ready),
        Next("study_bundle", when=bundle_ready),
        Next("chat"),
    ),
    description=(
        "Scopes the user's own case into settled specs, the first stage of a "
        "study. Take it once the user confirms they want their case modelled, "
        "or to resume an open study. Pass the picked topic and one paragraph "
        "on what is settled."
    ),
    spawn=(Spawn("watch", blocking=False, report=WatchReport),),
    tools=(
        "study_specs",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "networks",
        "stage",
        "feedback",
    ),
)
