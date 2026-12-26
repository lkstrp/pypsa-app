"""The board routes: read a record's board, hide a figure, restore it."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.boards import router as boards_router
from pypsa_app.backend.models import Project, ProjectRole, Run, RunStatus
from pypsa_app.backend.services.documents import service as documents
from tests.support.agent_monitors import add_run
from tests.support.networks import add_example_project, stamp_run_record
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from tests.support.networks import RecordedNetwork


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((boards_router, "/projects"),)


def board_url(record: RecordedNetwork, tail: str = "") -> str:
    return f"/projects/{record.project_id}/boards/results{tail}"


def solved_record(db: Session) -> RecordedNetwork:
    return add_example_project(db, admin_user(db))


def test_get_returns_the_catalogue_figures_of_a_solved_record(
    app: FastAPI, db: Session
) -> None:
    record = solved_record(db)

    res = TestClient(app).get(board_url(record), params={"scope_id": record.path})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["scope_id"] == record.path
    assert body["figures"]
    assert all(f["origin"] == "catalogue" for f in body["figures"])


def test_an_unsolved_record_has_no_figures(app: FastAPI, db: Session) -> None:
    record = add_example_project(db, admin_user(db), done=False)

    res = TestClient(app).get(board_url(record), params={"scope_id": record.path})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["figures"] == []
    assert body["skipped"][0]["skipped"] == "UNSOLVED"


def run_board(db: Session) -> tuple[str, str]:
    """A project with one run, as its id and the run's id."""
    project = add_project(db, admin_user(db))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        configfile="config/test.yaml",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    return project.id, str(run.id)


@pytest.mark.parametrize("kind", ["network", "run"])
def test_the_old_kind_words_are_refused(app: FastAPI, db: Session, kind: str) -> None:
    project_id, run_id = run_board(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/{kind}", params={"scope_id": run_id}
    )

    assert res.status_code == 422


def test_restore_on_a_compare_board_is_a_404(app: FastAPI, db: Session) -> None:
    project_id, run_id = run_board(db)

    res = TestClient(app).post(
        f"/projects/{project_id}/boards/compare/restore",
        params={"scope_id": run_id, "slug": "anything"},
    )

    assert res.status_code == 404


def test_the_map_scope_is_gone(app: FastAPI, db: Session) -> None:
    project_id, _ = run_board(db)
    client = TestClient(app)
    base = f"/projects/{project_id}/boards/map"

    read = client.get(base, params={"scope_id": str(project_id)})

    assert read.status_code == 422


def compare_run(db: Session, count: int = 3) -> tuple[str, str]:
    """A project with a run of `count` solved member records."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project=project)
    for i in range(count):
        stamp_run_record(project, run, f"m{i}.nc", name=f"m{i}")
    return project.id, str(run.id)


def test_get_on_a_compare_run_answers_its_catalogue(app: FastAPI, db: Session) -> None:
    project_id, run_id = compare_run(db)

    res = TestClient(app).get(
        f"/projects/{project_id}/boards/compare", params={"scope_id": run_id}
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["scope_kind"], body["scope_id"]) == ("compare", run_id)
    assert body["figures"]


@dataclass(frozen=True)
class Board:
    """One board as the client sees it: its base url and its scope parameter."""

    client: TestClient
    project: Project
    base: str
    scope_id: str

    @property
    def params(self) -> dict[str, str]:
        return {"scope_id": self.scope_id}


def results_board(app: FastAPI, db: Session) -> Board:
    record = solved_record(db)
    assert record.project is not None
    return Board(TestClient(app), record.project, board_url(record), record.path)


def compare_scope(app: FastAPI, db: Session) -> Board:
    project_id, run_id = compare_run(db)
    return Board(
        TestClient(app),
        db.get(Project, project_id),
        f"/projects/{project_id}/boards/compare",
        run_id,
    )


UNKNOWN_RUN = "3f7347ec-aad6-46d8-a3e4-0eb7d9069a9d"
SCOPES = {"results": results_board, "compare": compare_scope}


@pytest.mark.parametrize(
    ("kind", "unknown", "detail"),
    [
        ("results", "nope.record", "Network not found"),
        ("compare", UNKNOWN_RUN, f"Run '{UNKNOWN_RUN}' not found"),
    ],
)
def test_an_unknown_scope_is_a_404(
    app: FastAPI, db: Session, kind: str, unknown: str, detail: str
) -> None:
    board = SCOPES[kind](app, db)

    res = board.client.get(board.base, params={"scope_id": unknown})

    assert res.status_code == 404, res.text
    assert detail in res.json()["detail"]


@pytest.mark.parametrize("kind", ["results", "compare"])
def test_remove_then_restore_round_trips_the_board(
    app: FastAPI, db: Session, kind: str
) -> None:
    board = SCOPES[kind](app, db)
    before = board.client.get(board.base, params=board.params).json()
    slot = next(f for f in before["figures"] if f["slug"])

    removed = board.client.delete(
        f"{board.base}/entries/{slot['entry_id']}", params=board.params
    )
    assert removed.status_code == 200, removed.text
    assert slot["slug"] in [h["slug"] for h in removed.json()["hidden"]]
    assert len(removed.json()["hidden"]) == len(before["hidden"]) + 1
    assert slot["entry_id"] not in [f["entry_id"] for f in removed.json()["figures"]]

    restored = board.client.post(
        f"{board.base}/restore", params={**board.params, "slug": slot["slug"]}
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["hidden"] == before["hidden"]
    assert [f["entry_id"] for f in restored.json()["figures"]] == [
        f["entry_id"] for f in before["figures"]
    ]


@pytest.mark.parametrize(
    ("kind", "method", "tail", "extra"),
    [
        ("results", "delete", "/entries/x", {}),
        ("results", "post", "/restore", {"slug": "x"}),
        ("compare", "delete", "/entries/x", {}),
        ("compare", "post", "/restore", {"slug": "x"}),
    ],
)
def test_a_viewer_can_read_a_board_but_not_change_it(
    app: FastAPI, db: Session, kind: str, method: str, tail: str, extra: dict
) -> None:
    board = SCOPES[kind](app, db)
    viewer = add_user(db)
    add_member(db, board.project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    read = board.client.get(board.base, params=board.params)
    res = board.client.request(
        method, f"{board.base}{tail}", params={**board.params, **extra}
    )

    assert read.status_code == 200, read.text
    assert res.status_code == 403, res.text
    assert "editor role" in res.text


def add_body(db: Session, board: Board, *keys: str) -> dict[str, object]:
    """Return an add body holding `keys` of a chart by definition and by address."""
    figures = board.client.get(board.base, params=board.params).json()["figures"]
    definition = figures[0]["definition"]
    chart = documents.create(
        db,
        editor_access(board.project),
        "chart",
        "Chat chart",
        {"definition": definition},
        listed=False,
    )
    values = {
        "definition": definition,
        "title": "Typed",
        "caption": "why",
        "address": chart.address,
    }
    return {key: values[key] for key in keys}


def test_the_add_action_places_a_chart_by_its_address(
    app: FastAPI, db: Session
) -> None:
    board = results_board(app, db)
    body = add_body(db, board, "address")

    res = board.client.post(f"{board.base}/entries", params=board.params, json=body)

    assert res.status_code == 200, res.text
    placed = res.json()["figures"][-1]
    assert placed["document"]["address"] == body["address"]
    assert placed["origin"] == "added"


@pytest.mark.parametrize(
    "keys",
    [
        (),
        ("title",),
        ("definition",),
        ("definition", "title", "address"),
        ("address", "title"),
        ("address", "caption"),
    ],
)
def test_the_add_action_takes_a_titled_definition_or_an_address(
    app: FastAPI, db: Session, keys: tuple[str, ...]
) -> None:
    board = results_board(app, db)
    body = add_body(db, board, *keys)
    before = board.client.get(board.base, params=board.params).json()

    res = board.client.post(f"{board.base}/entries", params=board.params, json=body)

    assert res.status_code == 422, res.text
    assert board.client.get(board.base, params=board.params).json() == before


def test_a_file_board_lists_its_recipe_and_keeps_added_charts(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    put_file(project, "data/costs.csv", b"tech,capex,opex\nwind,5,1\n")
    url = f"/projects/{project.id}/boards/figure"
    params = {"scope_id": "data/costs.csv"}
    definition = {
        "source": "table",
        "form": "bar",
        "files": ["data/costs.csv"],
        "query": {"x": "tech", "value": "opex"},
    }
    with TestClient(app) as client:
        added = client.post(
            f"{url}/entries",
            params=params,
            json={"definition": definition, "title": "Opex"},
        )
        hidden = client.delete(f"{url}/entries/file-bars", params=params)
        restored = client.post(f"{url}/restore", params={**params, "slug": "file-bars"})

    assert added.status_code == 200, added.text
    assert [f["slug"] for f in added.json()["figures"]] == ["file-bars", None]
    assert [h["slug"] for h in hidden.json()["hidden"]] == ["file-bars"]
    assert [f["slug"] for f in restored.json()["figures"]] == ["file-bars", None]
