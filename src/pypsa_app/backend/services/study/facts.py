"""The facts the study's `Next` conditions read, answered from the study row."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import AgentSession
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.stage import study_stage
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from contextgraph import FactProvider

FACT_NAMES = ("specs_ready", "run_settled")


def study_facts(db: Session) -> FactProvider:
    """Return the provider of `specs_ready` and `run_settled` over `db`.

    `specs_ready` holds once the session's open study is at `pre-bundle` or
    `post-oracle`, `run_settled` at `post-oracle`. Both are false with no open
    study. An unknown name raises `KeyError`.
    """

    def provide(session_id: str, name: str) -> JsonValue:
        if name not in FACT_NAMES:
            raise KeyError(name)
        session = db.get_one(AgentSession, uuid.UUID(session_id))
        study = open_study_of(db, session.id)
        if study is None:
            return False
        stage = study_stage(db, study, profile_for_project(session.project))
        if name == "specs_ready":
            return stage in ("pre-bundle", "post-oracle")
        return stage == "post-oracle"

    return provide
