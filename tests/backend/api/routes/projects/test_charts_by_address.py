"""Who may read what an address shows through the chart-by-address route."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_charts import router
from pypsa_app.backend.models import Document, ProjectRole
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.documents import service
from tests.support.documents import compare_body
from tests.support.networks import add_example_project
from tests.support.users import (
    add_member,
    add_user,
    authenticate_as,
    editor_access,
)

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session
    from starlette.responses import Response


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, "/projects"),)


class Setup:
    def __init__(self, app: FastAPI, db: Session) -> None:
        self.app = app
        self.db = db
        record = add_example_project(db, add_user(db))
        assert record.project is not None
        self.project = record.project
        self.path = record.path
        self.editor = editor_access(self.project, add_user(db))
        self.client = TestClient(app)

    def login(self, role: ProjectRole | None) -> None:
        user = add_user(self.db)
        if role is not None:
            add_member(self.db, self.project, user, role)
        authenticate_as(self.app, user)

    def get(self, address: str) -> Response:
        return self.client.get(
            f"/projects/{self.project.id}/charts/by-address",
            params={"address": address},
        )

    def unlisted_chart(self) -> str:
        add_member(self.db, self.project, self.editor.user, ProjectRole.EDITOR)
        made = service.create(self.db, self.editor, "chart", "Capex", compare_body())
        document = self.db.get(Document, made.id)
        assert document is not None
        document.listed = False
        self.db.commit()
        return made.address


@pytest.fixture
def setup(app: FastAPI, db: Session) -> Setup:
    return Setup(app, db)


def test_another_member_reads_an_unlisted_chart(setup: Setup) -> None:
    address = setup.unlisted_chart()
    setup.login(ProjectRole.VIEWER)

    res = setup.get(address)

    assert res.status_code == 200, res.text
    assert (res.json()["title"], res.json()["listed"]) == ("Capex", False)


def test_a_non_member_gets_404(setup: Setup) -> None:
    address = setup.unlisted_chart()
    setup.login(None)

    assert setup.get(address).status_code == 404


def test_a_figure_hidden_on_its_board_is_still_drawn(setup: Setup) -> None:
    boards.remove_entry(setup.db, setup.editor, "results", setup.path, "cost-treemap")
    setup.login(ProjectRole.VIEWER)

    res = setup.get(f"network:{setup.path}#results/cost-treemap")

    assert res.status_code == 200, res.text
    assert res.json()["definition"]["source"] == "cost_treemap"


def test_a_malformed_address_is_422(setup: Setup) -> None:
    setup.login(ProjectRole.VIEWER)

    assert setup.get("nonsense").status_code == 422
