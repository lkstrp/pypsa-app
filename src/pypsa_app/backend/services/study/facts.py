"""The facts the study's `Next` conditions read, answered from the study row."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import AgentSession, StudyRun
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.stage import study_stage
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    from typing import Literal

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from contextgraph import FactProvider
    from pypsa_app.backend.models import Study

FACT_NAMES = (
    "specs_ready",
    "run_settled",
    "study_path",
    "study_controls",
    "exec_available",
)


def takes_change_path(*, study_controls: bool, exec_available: bool) -> bool:
    """Whether a study makes its changes in the checkout and runs without a bundle."""
    return exec_available and not study_controls


def change_path() -> bool:
    """`takes_change_path` for this instance's settings."""
    return takes_change_path(
        study_controls=settings.agent.study_controls,
        exec_available=settings.exec_active,
    )


def _study_path(db: Session, study: Study) -> Literal["change", "bundle"]:
    """Return the path of the study's latest run, told by whether it has a bundle.

    A forked study has no run of its own, so it takes the instance's path.
    """
    bundle = db.scalar(
        select(StudyRun.bundle)
        .where(StudyRun.study_id == study.id)
        .order_by(StudyRun.submitted_at.desc())
        .limit(1)
    )
    if bundle is None:
        return "change" if change_path() else "bundle"
    return "bundle" if bundle else "change"


def study_facts(db: Session) -> FactProvider:
    """Return the provider of the study's facts over `db`.

    `specs_ready` holds once the session's open study is at `pre-bundle` or
    `post-oracle`, `run_settled` at `post-oracle`. Both are false with no open
    study. `study_path` is `change` or `bundle` by the open study's latest run or,
    without one, by the instance's settings, None with no open study.
    `study_controls` is the instance's setting of that name, `exec_available`
    whether it can execute code. An unknown name raises
    `KeyError`.
    """

    def provide(session_id: str, name: str) -> JsonValue:
        if name not in FACT_NAMES:
            raise KeyError(name)
        if name == "study_controls":
            return settings.agent.study_controls
        if name == "exec_available":
            return settings.exec_active
        session = db.get_one(AgentSession, uuid.UUID(session_id))
        study = open_study_of(db, session.id)
        if name == "study_path":
            return None if study is None else _study_path(db, study)
        if study is None:
            return False
        stage = study_stage(db, study, profile_for_project(session.project))
        if name == "specs_ready":
            return stage in ("pre-bundle", "post-oracle")
        return stage == "post-oracle"

    return provide
