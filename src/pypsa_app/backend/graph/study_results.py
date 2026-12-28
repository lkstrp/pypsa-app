"""The study_results node: read a settled run, report it and close the study."""

from contextgraph import Interactive, Next, Spawn, Tier
from pypsa_app.backend.graph._reports import DiagnosisReport
from pypsa_app.backend.graph._study import (
    SettledRun,
    came_by_bundle,
    came_by_change,
)
from pypsa_app.backend.graph._watch import WatchReport

node = Interactive(
    id="study_results",
    title="Results",
    tier=Tier.STANDARD,
    accepts=SettledRun,
    facts=("study_path",),
    next=(
        Next("study_change", when=came_by_change),
        Next("study_bundle", when=came_by_bundle),
        Next("chat"),
    ),
    description=(
        "Reads the settled run of the study, writes its findings and closes "
        "the study. Take it with the run id once a run of the study has a verdict."
    ),
    spawn=(
        Spawn("diagnosis", blocking=True, report=DiagnosisReport),
        Spawn("watch", blocking=False, report=WatchReport),
    ),
    tools=(
        "study_specs",
        "study_close",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "runs",
        "backends",
        "stage",
        "feedback",
    ),
)
