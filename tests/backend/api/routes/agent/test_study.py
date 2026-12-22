"""The session study route: the open study with its stored bundle review."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentSession, Study
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding
from pypsa_app.backend.services.study.review import bundle_hash
from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.support.users import add_user, authenticate_as

BUNDLE = {"changes": [{"key": "a"}]}


def _study(db: Session, session_id: str, **fields: object) -> Study:
    session = db.get(AgentSession, uuid.UUID(session_id))
    study = Study(project_id=session.project_id, session_id=session.id, **fields)
    db.add(study)
    db.commit()
    return study


def _review() -> dict:
    return BundleReview(
        findings=[
            ReviewFinding(
                severity="blocking", target="frame", problem="p", evidence="a.py:1"
            )
        ],
        dry_run_ok=True,
        plain_summary="one blocker",
    ).model_dump(mode="json")


def _get(client: TestClient, session_id: str):
    return client.get(f"{AGENT_PREFIX}/sessions/{session_id}/study")


@pytest.mark.parametrize("bundle_changed", [False, True], ids=["current", "stale"])
def test_review_is_current_only_while_the_bundle_hash_matches(
    agent_client: TestClient, db: Session, session_id: str, *, bundle_changed: bool
) -> None:
    _study(
        db,
        session_id,
        bundle={"changes": []} if bundle_changed else BUNDLE,
        review=_review(),
        review_bundle_hash=bundle_hash(BUNDLE),
    )

    body = _get(agent_client, session_id).json()["study"]

    assert body["review_current"] is not bundle_changed
    assert body["review"]["plain_summary"] == "one blocker"
    assert body["review"]["findings"][0]["target"] == "frame"
    assert body["bundle"] == ({"changes": []} if bundle_changed else BUNDLE)
    assert body["stage"] == "scoping"


def test_no_review_is_not_current(
    agent_client: TestClient, db: Session, session_id: str
) -> None:
    _study(db, session_id, bundle=BUNDLE)

    body = _get(agent_client, session_id).json()["study"]

    assert body["review"] is None
    assert body["review_current"] is False


def test_no_open_study_is_null(agent_client: TestClient, session_id: str) -> None:
    r = _get(agent_client, session_id)

    assert r.status_code == 200
    assert r.json() == {"study": None}


def test_non_member_is_refused(
    agent_client: TestClient, app: FastAPI, db: Session, session_id: str
) -> None:
    _study(db, session_id)
    authenticate_as(app, add_user(db))

    assert _get(agent_client, session_id).status_code == 404
