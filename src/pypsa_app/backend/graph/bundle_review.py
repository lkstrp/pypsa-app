"""The bundle_review node: a fresh read of the study's bundle before submit."""

from contextgraph import Autonomous, Tier
from pypsa_app.backend.graph._reports import BundleReviewReport

__all__ = ["BundleReviewReport", "node"]

node = Autonomous(
    id="bundle_review",
    title="Bundle review",
    tier=Tier.STANDARD,
    report=BundleReviewReport,
    tools=("bundle_review", "review_knowledge"),
    writes=("bundle_hash", "study_id"),
    description=(
        "Reviews the study's bundle in a fresh context before submit and reports "
        "typed findings. The reviewer reads the bundle itself; the note carries "
        "what it cannot see. Reports not_reviewable when there is no bundle."
    ),
)
