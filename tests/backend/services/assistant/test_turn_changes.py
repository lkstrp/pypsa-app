"""`TurnChanges`: what a turn changed, recorded for its changes card and undo."""

from __future__ import annotations

import uuid

from pypsa_app.backend.schemas.agent import LayoutAdd, StageSurface
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges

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
    changes.note_report_created(RID)
    changes.note_study("study_specs")

    assert changes.to_record() == {
        "opened": [{"kind": "report", "id": str(RID), "slot": "side"}],
        "switched": [],
        "runs": [str(RUN)],
        "reports_created": [str(RID)],
        "reports_edited": {},
        "reports_written": {},
        "study_steps": ["study_specs"],
        "paths": [],
        "untracked": False,
    }
    assert not changes.is_empty()


def test_a_second_edit_keeps_the_first_pre_turn_text() -> None:
    changes = TurnChanges()

    changes.note_report_edited(RID, "original")
    changes.note_report_edited(RID, "after the first edit")

    assert changes.reports_edited == {RID: "original"}


def test_an_edit_of_a_report_created_this_turn_records_no_pre_text() -> None:
    changes = TurnChanges()

    changes.note_report_created(RID)
    changes.note_report_edited(RID, "")

    assert changes.reports_edited == {}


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
    changes.note_report_edited(RID, "a")
    changes.take_dirty()
    changes.note_report_edited(RID, "b")

    assert not changes.take_dirty()


def test_the_record_round_trips() -> None:
    changes = TurnChanges()
    changes.note_run(RUN)
    changes.note_report_edited(RID, "before")
    changes.note_report_written(RID, "after")
    changes.note_study("study_specs")

    again = TurnChanges.from_record(changes.to_record())

    assert again.to_record() == changes.to_record()
    assert again.reports_edited == {RID: "before"}
    assert again.reports_written == {RID: "after"}


def test_paths_and_an_untracked_window_land_in_the_record_once() -> None:
    changes = TurnChanges()

    changes.note_paths(["b.yaml", "a.yaml"])
    changes.note_untracked()
    assert changes.take_dirty()
    changes.note_paths(["a.yaml"])
    changes.note_untracked()

    assert not changes.take_dirty()
    assert TurnChanges.from_record(changes.to_record()) == changes
    assert changes.to_record()["paths"] == ["a.yaml", "b.yaml"]
    # The card lists files from the diff, not from the paths.
    assert changes.is_empty()


def test_a_section_only_turn_is_a_recorded_change_with_a_card() -> None:
    changes = TurnChanges()

    changes.note_switched({"run:abc"})

    assert changes.take_dirty()
    assert not changes.is_empty()
    again = TurnChanges.from_record(changes.to_record())
    assert again.switched == ["run:abc"]
    card = again.card(None, [], None, None, live=False)  # type: ignore[arg-type]
    assert card is not None
    assert card.switched == 1
    changes.note_switched(["run:abc"])
    assert not changes.take_dirty()
