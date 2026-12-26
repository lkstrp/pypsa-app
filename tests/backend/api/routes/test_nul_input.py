"""A NUL character in text input answers 422, not 500.

psycopg2 refuses a str parameter holding NUL on the client, before the query
goes out. SQLite accepts NUL, so on the sqlite leg a listener runs every str
parameter through psycopg2's own adapter to raise the same ValueError.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from psycopg2.extensions import adapt
from sqlalchemy import event
from sqlalchemy.engine import Engine

from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router

_NUL_DETAIL = "Text must not contain a NUL character"


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (projects_router, "/projects"),
        (members_router, "/projects"),
        (runs_router, "/runs"),
    )


def _quote_str_params(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,  # noqa: FBT001
) -> None:
    rows = parameters if executemany else [parameters]
    for row in rows:
        values = row.values() if isinstance(row, dict) else row
        for value in values:
            if isinstance(value, str):
                adapt(value).getquoted()


@pytest.fixture
def psycopg2_strings(db_engine: Engine) -> Iterator[None]:
    """Refuse NUL in str parameters like psycopg2 does, on the sqlite leg too."""
    if db_engine.dialect.name == "postgresql":
        yield
        return
    event.listen(db_engine, "before_cursor_execute", _quote_str_params)
    yield
    event.remove(db_engine, "before_cursor_execute", _quote_str_params)


@pytest.mark.usefixtures("psycopg2_strings")
def test_a_nul_in_text_input_answers_422(app: FastAPI) -> None:
    """A body name, a text and an in filter, and a member lookup."""
    client = TestClient(app, raise_server_exceptions=False)
    created = client.post("/projects/", json={"name": "plain"})
    assert created.status_code == 201, created.text
    text = '{"type":"text","value":"a\\u0000b"}'
    among = '{"type":"in","field":"workflow","values":["a\\u0000b"]}'

    for response in (
        client.post("/projects/", json={"name": "a\x00b"}),
        client.get("/projects/", params={"filter_q": text}),
        client.get("/runs/", params={"filter_q": among}),
        client.get(
            f"/projects/{created.json()['id']}/members/lookup", params={"q": "a\x00b"}
        ),
    ):
        assert response.status_code == 422, response.request.url
        assert _NUL_DETAIL in response.json()["detail"]


@pytest.mark.usefixtures("psycopg2_strings")
def test_escaped_backslash_before_u0000_is_no_nul(app: FastAPI) -> None:
    # The JSON text `a\\u0000b` is a backslash followed by "u0000b", no NUL.
    response = TestClient(app).post(
        "/projects/",
        content='{"name": "a\\\\u0000b"}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 201, response.text
    assert response.json()["name"] == "a\\u0000b"
