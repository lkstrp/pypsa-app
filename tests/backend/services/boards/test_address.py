"""The address: parse, print and resolve to a board figure."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import AddEntry
from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from tests.support.agent_monitors import add_run
from tests.support.networks import stamp_run_record
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import Board


class World:
    """A run with `count` solved member records and an editor."""

    def __init__(self, db: Session, count: int = 3) -> None:
        self.db = db
        self.project = add_project(db, admin_user(db))
        self.run = add_run(db, project=self.project, workflow="wf")
        self.run_id = str(self.run.id)
        self.editor = editor_access(self.project, role=ProjectRole.EDITOR)
        for i in range(count):
            stamp_run_record(
                self.project, self.run, f"m{i}.nc", name=f"m{i}", done=True
            )

    def board(self) -> Board:
        return boards.board(self.db, self.editor, "compare", self.run_id)

    def members(self) -> list[str]:
        return [m.id for m in run_members(self.db, self.project, self.run)]

    def chart(self, networks: list[str]) -> CompareChart:
        return CompareChart(
            source="compare",
            form="stacked",
            query=CompareQuery(metric="capex", by="carrier"),
            networks=networks,
        )


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        (
            "network:results/a/n.nc#results/energy-flows",
            Address(
                surface="network:results/a/n.nc",
                section="results",
                item="energy-flows",
            ),
        ),
        (
            f"run:{uuid.UUID(int=1)}#compare",
            Address(surface=f"run:{uuid.UUID(int=1)}", section="compare"),
        ),
        ("inputs:x", Address(surface="inputs:x")),
    ],
)
def test_parse_and_print_round_trip(text: str, parsed: Address) -> None:
    assert Address.parse(text) == parsed
    assert str(parsed) == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "x",
        "Network:a",
        "1net:a",
        ":a",
        "network:",
        "inputs:x#",
        "inputs:x#/y",
        "inputs:x#a/",
        "a" * 33 + ":x",
    ],
)
def test_malformed_text_is_refused(text: str) -> None:
    with pytest.raises(UnprocessableError):
        Address.parse(text)


def _resolve(world: World, text: str):
    return boards.resolve_address(world.db, world.editor, Address.parse(text))


def test_a_recipe_slug_resolves_to_its_figure(db: Session) -> None:
    world = World(db)
    slug = next(f.slug for f in world.board().figures if f.slug)
    figure = _resolve(world, f"run:{world.run_id}#compare/{slug}")
    assert (figure.slug, figure.origin) == (slug, "catalogue")


def test_a_hidden_slug_resolves_to_its_recipe_definition(db: Session) -> None:
    world = World(db)
    slug = next(f.slug for f in world.board().figures if f.slug)
    boards.remove_entry(db, world.editor, "compare", world.run_id, slug)
    assert slug in [h.slug for h in world.board().hidden]
    figure = _resolve(world, f"run:{world.run_id}#compare/{slug}")
    assert (figure.slug, figure.origin) == (slug, "catalogue")


def test_a_stored_appended_row_resolves_by_its_entry_id(db: Session) -> None:
    world = World(db)
    chart = world.chart(world.members()[:2])
    board = boards.add_entry(
        db, world.editor, "compare", world.run_id, AddEntry(definition=chart, title="T")
    )
    added = board.figures[-1]
    figure = _resolve(world, f"run:{world.run_id}#compare/{added.entry_id}")
    assert (figure.entry_id, figure.origin, figure.title) == (
        added.entry_id,
        "added",
        "T",
    )


def test_a_skipped_recipe_is_refused_with_its_reason(db: Session) -> None:
    world = World(db, count=1)
    skipped = world.board().skipped[0]
    with pytest.raises(UnprocessableError, match=str(skipped.skipped)):
        _resolve(world, f"run:{world.run_id}#compare/{skipped.slug}")


def test_an_unknown_item_is_not_found(db: Session) -> None:
    world = World(db)
    with pytest.raises(NotFoundError):
        _resolve(world, f"run:{world.run_id}#compare/nope")


def test_a_view_without_an_item_is_refused(db: Session) -> None:
    world = World(db, count=0)
    with pytest.raises(UnprocessableError):
        _resolve(world, f"run:{world.run_id}#compare")


@pytest.mark.parametrize(
    "text",
    [
        "network:a.nc#compare/x",
        "inputs:x#results/y",
        "run:{run}/x",
        "run:{run}",
        "other:x",
    ],
)
def test_an_other_pairing_is_refused_with_the_valid_sections(
    db: Session, text: str
) -> None:
    world = World(db, count=0)
    with pytest.raises(UnprocessableError, match="valid"):
        _resolve(world, text.replace("{run}", world.run_id))


def test_a_run_with_no_folder_is_not_found(db: Session) -> None:
    world = World(db, count=0)
    with pytest.raises(NotFoundError, match="no run folder"):
        _resolve(world, f"run:{world.run_id}#inputs/regions")


def test_run_inputs_open_the_inputs_board_of_its_folder(db: Session) -> None:
    world = World(db, count=0)
    world.project.model_id = "pypsa-eur"
    world.run.config_snapshot = "run:\n  name: test\n"
    db.commit()
    # the project holds nothing of folder `test`, so its inputs board is not found
    with pytest.raises(NotFoundError, match="'test'"):
        _resolve(world, f"run:{world.run_id}#inputs/regions")
