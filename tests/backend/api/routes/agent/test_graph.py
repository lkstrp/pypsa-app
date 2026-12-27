"""The admin route serving the loaded graph."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.support.users import add_user, anonymous, authenticate_as

GRAPH_URL = f"{AGENT_PREFIX}/graph"


def test_an_admin_gets_the_graph_with_one_hash_across_requests(
    agent_client: TestClient,
) -> None:
    first = agent_client.get(GRAPH_URL)
    second = agent_client.get(GRAPH_URL)

    assert first.status_code == 200
    body = first.json()
    assert len(body["nodes"]) == 7
    assert body["edges"]
    assert {n["model"] for n in body["nodes"]} == {"default-model", None}
    assert second.json()["hash"] == body["hash"]


@pytest.mark.parametrize(
    ("signed_in", "status"), [(False, 401), (True, 403)], ids=["anonymous", "member"]
)
def test_the_graph_is_admin_only(
    app: FastAPI,
    db: Session,
    agent_client: TestClient,
    *,
    signed_in: bool,
    status: int,
) -> None:
    if signed_in:
        authenticate_as(app, add_user(db))
    else:
        anonymous(app)

    assert agent_client.get(GRAPH_URL).status_code == status
