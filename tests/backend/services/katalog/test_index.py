"""The index as the service reads it from the fake Katalog."""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.katalog import index
from pypsa_app.backend.services.katalog.index import IndexState
from tests.support.katalog import FakeKatalog, age_copy, write_run
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _configured(katalog: FakeKatalog, tmp_path: Path) -> None:
    configure(katalog.url, tmp_path)


def configure(url: str, tmp_path: Path) -> None:
    settings_override(katalog={"url": url}, app={"data_dir": str(tmp_path / "data")})


def publish(katalog: FakeKatalog, tmp_path: Path, run_id: str) -> None:
    katalog.publish(write_run(tmp_path / run_id, run_id))


def run_ids(view: index.IndexView) -> list[str]:
    assert view.index is not None
    return sorted(run.id for run in view.index.runs)


def test_first_read_is_fresh(katalog: FakeKatalog, tmp_path: Path) -> None:
    publish(katalog, tmp_path, "alpha")

    view = index.read_index()

    assert (view.state, view.note) == (IndexState.FRESH, None)
    assert view.fetched_at is not None
    assert run_ids(view) == ["alpha"]


def test_a_second_read_within_the_interval_makes_no_request(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()

    view = index.read_index()

    assert view.state is IndexState.FRESH
    assert katalog.requests == ["/index.json"]


def test_a_due_read_picks_up_a_new_run(katalog: FakeKatalog, tmp_path: Path) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()
    publish(katalog, tmp_path, "beta")
    age_copy(tmp_path / "data")

    assert run_ids(index.read_index()) == ["alpha", "beta"]


def test_current_index_is_the_stored_copy(katalog: FakeKatalog, tmp_path: Path) -> None:
    publish(katalog, tmp_path, "alpha")
    assert index.current_index() is None
    assert katalog.requests == []

    index.read_index()

    stored = index.current_index()
    assert stored is not None
    assert stored.run("alpha") is not None
    assert katalog.requests == ["/index.json"]


def test_unreachable_with_a_copy_is_stale(katalog: FakeKatalog, tmp_path: Path) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()
    katalog.stop()
    age_copy(tmp_path / "data")

    view = index.read_index()

    assert view.state is IndexState.STALE
    assert view.fetched_at is not None
    assert view.note is not None
    assert f"{view.fetched_at:%Y-%m-%d}" in view.note
    assert run_ids(view) == ["alpha"]


def test_unreachable_without_a_copy_is_missing(
    katalog: FakeKatalog, caplog: pytest.LogCaptureFixture
) -> None:
    katalog.stop()

    view = index.read_index()

    assert view == index.IndexView(
        IndexState.MISSING,
        None,
        None,
        "the Katalog could not be read yet and no earlier list is stored",
    )
    [record] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert record.exc_info is not None


BAD_INDEXES = {
    "invalid-json": b"{not json",
    "oversized": b'{"schema_version": 1, "runs": [], "retired": []}'
    + b" " * (8 * 1024 * 1024),
    "unknown-schema": b'{"schema_version": 2, "runs": [], "retired": []}',
}


@pytest.mark.parametrize("answer", [*BAD_INDEXES, "redirect"])
def test_a_bad_answer_keeps_the_last_good_copy(
    katalog: FakeKatalog,
    tmp_path: Path,
    answer: str,
) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()
    if answer == "redirect":
        katalog.redirect()
    else:
        katalog.serve_index(BAD_INDEXES[answer])
    age_copy(tmp_path / "data")

    view = index.read_index()

    assert view.state is IndexState.STALE
    assert run_ids(view) == ["alpha"]
    assert katalog.requests == ["/index.json", "/index.json"]


def test_a_failure_spaces_the_next_attempt(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    katalog.serve_index(b"{not json")

    index.read_index()
    assert index.read_index().state is IndexState.MISSING
    assert len(katalog.requests) == 1

    age_copy(tmp_path / "data")
    index.read_index()
    assert len(katalog.requests) == 2


def test_a_copy_that_no_longer_parses_is_replaced(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()
    [copy] = (tmp_path / "data" / "katalog").glob("*/index.json")
    copy.write_bytes(b"{not json")

    assert index.current_index() is None
    assert run_ids(index.read_index()) == ["alpha"]


def test_off_makes_no_request(katalog: FakeKatalog, tmp_path: Path) -> None:
    configure("", tmp_path)

    view = index.read_index()

    assert view == index.IndexView(
        IndexState.OFF, None, None, "the Katalog is turned off on this instance"
    )
    assert index.current_index() is None
    assert katalog.requests == []


def test_another_address_has_its_own_copy(katalog: FakeKatalog, tmp_path: Path) -> None:
    publish(katalog, tmp_path, "alpha")
    index.read_index()

    configure(f"{katalog.url}/other", tmp_path)

    assert index.current_index() is None
    assert index.read_index().state is IndexState.MISSING


def test_object_url(katalog: FakeKatalog, tmp_path: Path) -> None:
    configure(f"{katalog.url}/", tmp_path)

    assert index.object_url("ab" * 32) == f"{katalog.url}/objects/{'ab' * 32}"


def test_a_failed_replace_leaves_no_temporary_file(
    katalog: FakeKatalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish(katalog, tmp_path, "alpha")

    def full_disk(*_args: object) -> None:
        msg = "No space left on device"
        raise OSError(msg)

    monkeypatch.setattr(os, "replace", full_disk)

    view = index.read_index()

    assert view.state is IndexState.MISSING
    stored = (tmp_path / "data" / "katalog").glob("*/*")
    assert [path.name for path in stored] == ["failed"]
