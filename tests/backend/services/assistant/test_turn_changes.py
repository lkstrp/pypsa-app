"""`TurnChanges`: what a turn changed, recorded for its changes card and undo."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.agent import CardTab, LayoutAdd, StageSurface
from pypsa_app.backend.schemas.boards import RowChange
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.workdir.git import ChangedFile
from pypsa_app.backend.workdir.history import TurnDiff
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

RID = uuid.UUID("4f2a0000-0000-4000-8000-000000000001")
RUN = uuid.UUID("9c1b0000-0000-4000-8000-000000000002")


def test_a_fresh_record_is_empty_and_clean() -> None:
    changes = TurnChanges()

    assert changes.is_empty()
    assert not changes.take_dirty()


def test_each_note_lands_in_the_record() -> None:
    changes = TurnChanges()
    surface = StageSurface(kind="report", id=str(RID))

    changes.note_opened([LayoutAdd(surface=surface, slot="side", anchor=None)])
    changes.note_run(RUN)
    changes.note_document(RID, "created")
    changes.note_study("study_specs")

    assert changes.to_record() == {
        "opened": [{"kind": "report", "id": str(RID), "slot": "side"}],
        "switched": [],
        "runs": [str(RUN)],
        "documents": {str(RID): "created"},
        "rows": [],
        "study_steps": ["study_specs"],
        "paths": {},
        "leftovers": [],
        "untracked": False,
        "writing": False,
        "committed": False,
    }
    assert not changes.is_empty()


def test_a_document_made_this_turn_stays_created_after_an_edit() -> None:
    changes = TurnChanges()

    changes.note_document(RID, "created")
    changes.note_document(RID, "edited")

    assert changes.documents == {RID: "created"}


def test_a_document_edited_twice_is_noted_once() -> None:
    changes = TurnChanges()

    changes.note_document(RID, "edited")
    changes.take_dirty()
    changes.note_document(RID, "edited")

    assert changes.documents == {RID: "edited"}
    assert not changes.take_dirty()


def test_a_card_shows_a_file_name_that_is_not_utf8(db: Session) -> None:
    file = ChangedFile("K\udcf6ln.csv", "added", 1, 0, None)
    diff = TurnDiff("p", "c", "from", "to", [file])

    card = TurnChanges().card(db, diff, live=False)

    assert [f.path for f in card.files] == ["K\ufffdln.csv"]


def test_take_dirty_reports_a_change_once() -> None:
    changes = TurnChanges()
    changes.note_run(RUN)

    assert changes.take_dirty()
    assert not changes.take_dirty()
    changes.note_study("x")
    assert changes.take_dirty()


def test_a_repeat_note_is_not_a_change() -> None:
    changes = TurnChanges()
    changes.note_run(RUN)
    changes.take_dirty()

    changes.note_run(RUN)
    assert not changes.take_dirty()
    changes.note_document(RID, "edited")
    changes.take_dirty()
    changes.note_document(RID, "edited")

    assert not changes.take_dirty()


def test_the_record_round_trips() -> None:
    changes = TurnChanges()
    changes.note_run(RUN)
    changes.note_document(RID, "edited")
    changes.note_study("study_specs")
    row = RowChange(entry_id=RUN, before=None, after=RID, made=True)
    changes.note_row(row)

    again = TurnChanges.from_record(changes.to_record())

    assert again.to_record() == changes.to_record()
    assert again.documents == {RID: "edited"}
    assert again.rows == [row]


def test_a_turn_that_only_changed_a_board_row_has_a_card() -> None:
    changes = TurnChanges()

    changes.note_row(RowChange(entry_id=RUN, before=RID, after=RUN, made=False))

    assert changes.take_dirty()
    assert not changes.is_empty()


def test_the_card_names_a_chart_the_turn_only_placed(db: Session) -> None:
    project = add_project(db, admin_user(db))
    chart = documents.create(
        db,
        editor_access(project),
        "chart",
        "Capacity",
        ChartBody.model_validate(
            {
                "definition": {
                    "source": "statistics",
                    "query": {"metric": "optimal_capacity"},
                    "networks": ["n.record"],
                }
            }
        ),
    )
    changes = TurnChanges()
    changes.note_row(RowChange(entry_id=RUN, before=None, after=chart.id, made=True))

    card = changes.card(db, live=False)

    assert card is not None
    assert [(d.title, d.action) for d in card.documents] == [("Capacity", "placed")]


def test_paths_and_an_untracked_window_land_in_the_record() -> None:
    changes = TurnChanges()

    changes.note_paths(["b.yaml", "a.yaml"])
    changes.note_untracked()
    assert changes.take_dirty()
    changes.note_untracked()
    assert not changes.take_dirty()
    # A later change counts from then on.
    changes.note_paths(["a.yaml"])

    assert changes.take_dirty()
    assert TurnChanges.from_record(changes.to_record()) == changes
    assert list(changes.to_record()["paths"]) == ["a.yaml", "b.yaml"]
    # The card lists files from the diff, not from the paths.
    assert changes.is_empty()


def test_a_section_only_turn_is_a_recorded_change_with_a_card() -> None:
    changes = TurnChanges()

    changes.note_switched({"run:abc"})

    assert changes.take_dirty()
    assert not changes.is_empty()
    again = TurnChanges.from_record(changes.to_record())
    assert again.switched == ["run:abc"]
    card = again.card(None, live=False)  # type: ignore[arg-type]
    assert card is not None
    assert [(t.kind, t.id, t.action) for t in card.tabs] == [("run", "abc", "switched")]
    changes.note_switched(["run:abc"])
    assert not changes.take_dirty()


def test_the_card_names_each_tab_once_opened_before_switched() -> None:
    changes = TurnChanges()
    report = StageSurface(kind="report", id=str(RID))

    changes.note_switched(["run:abc", f"report:{RID}", "file:dir/a:b.yaml"])
    changes.note_opened([LayoutAdd(surface=report, slot="side", anchor=None)])
    changes.note_opened([LayoutAdd(surface=report, slot="main", anchor=None)])
    card = changes.card(None, live=True)  # type: ignore[arg-type]

    assert card is not None
    assert card.tabs == [
        CardTab(kind="report", id=str(RID), action="opened"),
        CardTab(kind="run", id="abc", action="switched"),
        CardTab(kind="file", id="dir/a:b.yaml", action="switched"),
    ]
