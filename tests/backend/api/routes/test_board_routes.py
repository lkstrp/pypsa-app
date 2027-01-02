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
from tests.support.boards import seed_added_rows
from tests.support.networks import (
    add_example_project,
    add_project_record,
    dispatch_network,
    solved,
    stamp_run_record,
)
from tests.support.ratelimit import limit_expensive_to_one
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
    import httpx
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


def test_an_unknown_kind_or_scope_is_refused(app: FastAPI, db: Session) -> None:
    project_id, run_id = run_board(db)
    client = TestClient(app, raise_server_exceptions=False)

    def read(kind: str, scope_id: str) -> httpx.Response:
        return client.get(
            f"/projects/{project_id}/boards/{kind}", params={"scope_id": scope_id}
        )

    assert {read(kind, run_id).status_code for kind in ("network", "run", "map")} == {
        422
    }
    for kind, unknown, detail in (
        ("results", "nope.record", "Network nope.record not found"),
        ("compare", UNKNOWN_RUN, f"Run '{UNKNOWN_RUN}' not found"),
    ):
        res = read(kind, unknown)
        assert res.status_code == 404, res.text
        assert detail in res.json()["detail"]


def compare_run(db: Session, count: int = 3) -> tuple[str, str]:
    """A project with a run of `count` solved member records."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project=project)
    for i in range(count):
        stamp_run_record(project, run, f"m{i}.nc", name=f"m{i}")
    return project.id, str(run.id)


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


@pytest.mark.parametrize("kind", ["results", "compare"])
def test_an_editor_changes_a_board_a_viewer_only_reads(
    app: FastAPI, db: Session, kind: str
) -> None:
    """Hiding then restoring a slot gives the same board back."""
    board = SCOPES[kind](app, db)
    read = board.client.get(board.base, params=board.params)
    assert read.status_code == 200, read.text
    before = read.json()
    assert (before["scope_kind"], before["scope_id"]) == (kind, board.scope_id)
    assert {f["origin"] for f in before["figures"]} == {"catalogue"}
    slot = next(f for f in before["figures"] if f["slug"])
    entry = f"{board.base}/entries/{slot['entry_id']}"
    restore = f"{board.base}/restore"
    slug = {**board.params, "slug": slot["slug"]}

    removed = board.client.delete(entry, params=board.params)
    assert removed.status_code == 200, removed.text
    assert slot["slug"] in [h["slug"] for h in removed.json()["hidden"]]
    assert len(removed.json()["hidden"]) == len(before["hidden"]) + 1
    assert slot["entry_id"] not in [f["entry_id"] for f in removed.json()["figures"]]

    restored = board.client.post(restore, params=slug)
    assert restored.status_code == 200, restored.text
    assert restored.json()["hidden"] == before["hidden"]
    assert restored.json()["figures"] == before["figures"]

    viewer = add_user(db)
    add_member(db, board.project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    seen = board.client.get(board.base, params=board.params)
    assert seen.status_code == 200, seen.text
    for refused in (
        board.client.delete(entry, params=board.params),
        board.client.post(restore, params=slug),
    ):
        assert refused.status_code == 403, refused.text
        assert "editor role" in refused.text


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


def test_a_board_caption_holds_at_most_4000_characters(
    app: FastAPI, db: Session
) -> None:
    board = results_board(app, db)
    figures = board.client.get(board.base, params=board.params).json()["figures"]
    [horizon] = [f for f in figures if f["slug"] == "balance-horizon"]
    # A definition the board does not draw yet, so the caption is stored.
    body = {"definition": {**horizon["definition"], "fold": 5}, "title": "Typed"}

    def add(length: int) -> httpx.Response:
        return board.client.post(
            f"{board.base}/entries",
            params=board.params,
            json={**body, "caption": "c" * length},
        )

    assert add(4001).status_code == 422
    added = add(4000)
    assert added.status_code == 200, added.text
    document = added.json()["figures"][-1]["document"]
    stored = documents.read(db, editor_access(board.project), uuid.UUID(document["id"]))
    assert stored.body.caption == "c" * 4000


def test_a_board_holds_at_most_200_added_figures(app: FastAPI, db: Session) -> None:
    board = results_board(app, db)
    body = add_body(db, board, "definition", "title")
    read = board.client.get(board.base, params=board.params).json()
    seed_added_rows(db, board.project.id, read["scope_id"], 199)
    [horizon] = [f for f in read["figures"] if f["slug"] == "balance-horizon"]

    def add(**item: object) -> httpx.Response:
        return board.client.post(
            f"{board.base}/entries", params=board.params, json=item
        )

    # The body's definition is a figure the board already draws, so it adds none.
    assert add(**body).status_code == 200
    drawn = horizon["definition"]
    assert add(definition={**drawn, "fold": 5}, title="200th").status_code == 200

    refused = add(definition={**drawn, "fold": 6}, title="201st")

    assert refused.status_code == 422, refused.text
    assert "at most 200" in refused.json()["detail"]


def test_a_second_add_past_the_expensive_limit_is_429(
    app: FastAPI, db: Session
) -> None:
    record = add_project_record(db, admin_user(db), solved(dispatch_network()))
    board = Board(TestClient(app), record.project, board_url(record), record.path)
    body = add_body(db, board, "definition", "title")
    limit_expensive_to_one(app)

    codes = [
        board.client.post(
            f"{board.base}/entries", params=board.params, json=body
        ).status_code
        for _ in range(2)
    ]

    assert codes == [200, 429]
