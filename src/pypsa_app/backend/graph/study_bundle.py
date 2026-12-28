"""The study_bundle node: write, check and submit the study's bundle."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport
from pypsa_app.backend.graph._study import run_settled
from pypsa_app.backend.graph._watch import Watching, WatchReport

node = Interactive(
    id="study_bundle",
    title="Bundle",
    tier=Tier.STANDARD,
    accepts=Watching,
    facts=("run_settled",),
    next=(Next("study_results", when=run_settled), Next("chat")),
    description=(
        "Writes, checks, reviews and submits the study's bundle once its specs "
        "pass. Take it from "
        "study_scope, or back from study_results."
    ),
    spawn=(
        Spawn("bundle_review", blocking=True, report=BundleReviewReport),
        Spawn("watch", blocking=False, report=WatchReport),
    ),
    tools=(
        "study_specs",
        "study_bundle",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "backends",
        "stage",
        "feedback",
    ),
)
