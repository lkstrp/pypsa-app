"""The door over the hub tree: listing, peeking and materializing lazy links."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.errors import BlobGoneError, NotFoundError
from pypsa_app.backend.models import StorePublishRequest
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.projects import workdir as wd
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from runner.plugin.pypsa_app_snapshot.walk import tier_object
from runner.sitetier import tier_root
from tests.support.door import add_pypsa_eur_run
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.workdir import put_file, tier_fetcher

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

BIG = b"b" * 500


@pytest.fixture
def door(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    """A project whose large row is a dangling tier link, beside a real file."""
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store_lazy_min_bytes=100)
        put_file(project, "results/big.nc", BIG)
        put_file(project, "results/small.csv", b"abc")
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        assert not (project_dir(project) / "results/big.nc").exists()
        yield db, project


def listing(result: files.DoorListing) -> list[tuple[str, str, int | None]]:
    return [(e.name, e.kind, e.size) for e in result.entries]


def test_index_lists_real_files_and_lazy_links_as_files_with_sizes(door) -> None:
    db, project = door

    result = files.index(db, project, "results")

    assert listing(result) == [("big.nc", "file", 500), ("small.csv", "file", 3)]
    assert (result.path, result.stale, result.run_id) == ("results", False, None)
    assert not (project_dir(project) / "results/big.nc").exists()


def test_index_of_an_unknown_dir_is_not_found(door) -> None:
    db, project = door
    with pytest.raises(NotFoundError):
        files.index(db, project, "nowhere")


def test_index_during_a_live_run_is_stale(door) -> None:
    db, project = door
    run = add_pypsa_eur_run(db, project)

    result = files.index(db, project, "results")

    assert (result.stale, result.run_id) == (True, str(run.id))


async def test_materialize_of_a_lazy_link_fetches_it(door) -> None:
    db, project = door

    (state,) = await files.materialize(db, project, ["results/big.nc"])

    assert (state.path, state.state, state.size) == ("results/big.nc", "present", 500)
    assert (project_dir(project) / "results/big.nc").read_bytes() == BIG


async def test_materialize_of_a_directory_fetches_each_file_beneath_it(door) -> None:
    db, project = door

    states = await files.materialize(db, project, ["results"])

    assert {s.path: (s.state, s.size) for s in states} == {
        "results/big.nc": ("present", 500),
        "results/small.csv": ("present", 3),
    }
    assert (project_dir(project) / "results/big.nc").exists()


async def test_a_fetched_lazy_link_requests_no_publish(door) -> None:
    db, project = door
    before = db.scalar(sa.select(sa.func.count()).select_from(StorePublishRequest))

    await files.materialize(db, project, ["results/big.nc"])

    assert (
        db.scalar(sa.select(sa.func.count()).select_from(StorePublishRequest)) == before
    )


async def test_materialize_of_a_blob_the_store_lacks_is_not_found(door) -> None:
    db, project = door
    digest = "f" * 64
    link = project_dir(project) / "results/gone.nc"
    link.symlink_to(tier_object(Path(tier_root(str(store_dir()))), digest))

    with pytest.raises(BlobGoneError):
        await files.materialize(db, project, ["results/gone.nc"])
    assert not link.is_symlink()


async def test_a_gone_fetch_keeps_a_replacement_written_during_it(door) -> None:
    db, project = door
    link = project_dir(project) / "results/gone.nc"
    link.symlink_to(tier_object(Path(tier_root(str(store_dir()))), "f" * 64))

    def replaced_then_gone(_digest: str, _size: int | None) -> Path:
        link.unlink()
        link.write_bytes(b"new upload")
        msg = "gone"
        raise BlobGoneError(msg)

    with tier_fetcher(replaced_then_gone), pytest.raises(BlobGoneError):
        await files.materialize(db, project, ["results/gone.nc"])
    assert link.read_bytes() == b"new upload"


async def test_download_of_a_directory_over_a_bucket_miss_fails_blob_gone(
    door,
) -> None:
    db, project = door
    link = project_dir(project) / "results/gone.nc"
    link.symlink_to(tier_object(Path(tier_root(str(store_dir()))), "f" * 64))

    with pytest.raises(BlobGoneError):
        await wd.workdir_download(db, project, "results")


@pytest.fixture
def gone_link(door) -> Iterator[None]:
    """A dangling tier link whose blob every source reports gone."""
    _db, project = door
    link = project_dir(project) / "results/gone.nc"
    link.symlink_to(tier_object(Path(tier_root(str(store_dir()))), "f" * 64))

    def gone(_digest: str, _size: int | None) -> Path:
        msg = "This file is no longer on the cluster"
        raise BlobGoneError(msg)

    with tier_fetcher(gone):
        yield


@pytest.mark.usefixtures("gone_link")
async def test_materialize_of_a_directory_holding_a_gone_blob_fails_blob_gone(
    door,
) -> None:
    db, project = door

    with pytest.raises(BlobGoneError):
        await files.materialize(db, project, ["results"])


@pytest.mark.usefixtures("gone_link")
async def test_download_of_a_directory_holding_a_gone_blob_fails_blob_gone(
    door,
) -> None:
    db, project = door

    with pytest.raises(BlobGoneError):
        await wd.workdir_download(db, project, "results")


async def test_materialize_of_no_file_is_missing(door) -> None:
    db, project = door

    (state,) = await files.materialize(db, project, ["results/none.nc"])

    assert state.state == "missing"


async def test_materialize_file_is_missing_for_a_directory(door) -> None:
    db, project = door

    state = await files.materialize_file(db, project, "results")

    assert state.state == "missing"


async def test_a_live_run_fetches_lazy_links_and_blocks_what_is_not_on_the_hub(
    door,
) -> None:
    db, project = door
    run = add_pypsa_eur_run(db, project)

    states = await files.materialize(db, project, ["results/big.nc", "results/none.nc"])

    assert [(s.path, s.state) for s in states] == [
        ("results/big.nc", "present"),
        ("results/none.nc", "live"),
    ]
    assert states[1].run_id == str(run.id)
    assert (project_dir(project) / "results/big.nc").resolve().is_file()


def test_peek_reports_a_lazy_link_present_with_its_size_and_fetches_nothing(
    door,
) -> None:
    db, project = door

    states = files.peek(db, project, ["results/big.nc", "results/small.csv", "nope"])

    assert [(s.path, s.state, s.size) for s in states] == [
        ("results/big.nc", "present", 500),
        ("results/small.csv", "present", 3),
        ("nope", "missing", None),
    ]
    assert states[1].mtime_ns is not None
    assert not (project_dir(project) / "results/big.nc").exists()


def test_peek_under_a_live_run_blocks_a_path_not_on_the_hub(door) -> None:
    db, project = door
    add_pypsa_eur_run(db, project)

    states = files.peek(db, project, ["results/small.csv", "nope"])

    assert [(s.path, s.state) for s in states] == [
        ("results/small.csv", "present"),
        ("nope", "live"),
    ]
