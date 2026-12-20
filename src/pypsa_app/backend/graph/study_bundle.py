"""The study_bundle node: write, check and submit the study's bundle."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport
from pypsa_app.backend.graph._study import run_settled

node = Interactive(
    id="study_bundle",
    tier=Tier.STANDARD,
    facts=("run_settled",),
    next=(Next("study_results", when=run_settled), Next("chat")),
    description=(
        "Writes, checks, reviews and submits the study's bundle once its specs "
        "pass. Take it from study_scope, never from another node."
    ),
    spawn=(Spawn("bundle_review", blocking=True, report=BundleReviewReport),),
    tools=(
        "study_specs",
        "study_bundle",
        "knowledge",
        "policy",
        "reports",
        "charts",
        "networks",
        "exec",
        "backends",
        "stage",
        "feedback",
    ),
)
