"""Where a study stands, read off its row.

Post-oracle once a submitted run has settled, pre-bundle once the pre-bundle
specs check passes, else scoping.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import StudyRun
from pypsa_app.backend.services.study.specs import check_specs

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Study
    from pypsa_app.backend.schemas.study import Stage
    from pypsa_app.backend.workflows.profile import WorkflowProfile


def study_stage(db: Session, study: Study, profile: WorkflowProfile | None) -> Stage:
    """Return the stage `study` is in."""
    settled = db.scalar(
        select(StudyRun.run_id)
        .where(StudyRun.study_id == study.id, StudyRun.verdict.is_not(None))
        .limit(1)
    )
    if settled is not None:
        return "post-oracle"
    if not check_specs(study.specs or {}, "pre-bundle", profile).failed:
        return "pre-bundle"
    return "scoping"


__all__ = ["study_stage"]
