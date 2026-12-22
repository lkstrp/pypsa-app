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
from pypsa_app.backend.services.projects.file_links import list_files, mint_url
from pypsa_app.backend.services.projects.source import SourceUnavailableError
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from runner.plugin.pypsa_app_snapshot._walk import tier_object
from runner.sitetier import tier_root
from tests.support.door import add_pypsa_eur_run
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.template import downloads_fail, source_state
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.project_files import ProjectFilesListing

BIG = b"b" * 500


@pytest.fixture
def door(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    """A project whose large row is a dangling tier link, beside a real file."""
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 100})
        put_file(project, "results/big.nc", BIG)
        put_file(project, "results/small.csv", b"abc")
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        assert not (project_dir(project) / "results/big.nc").exists()
        yield db, project


class _Grant:
    def __init__(self, project) -> None:
        self.model = project


def listing(result: ProjectFilesListing) -> list[tuple[str, str, int | None]]:
    return [(e.name, e.kind, e.size) for e in result.entries]


async def test_a_listing_shows_real_files_and_lazy_links_as_files_with_sizes(
    door,
) -> None:
    db, project = door

    result = await list_files(db, _Grant(project), "results", "")

    assert listing(result) == [("big.nc", "file", 500), ("small.csv", "file", 3)]
    assert (result.path, result.stale, result.run_id) == ("results", False, None)
    assert not (project_dir(project) / "results/big.nc").exists()


async def test_a_listing_of_an_unknown_dir_is_not_found(door) -> None:
    db, project = door
    with pytest.raises(NotFoundError):
        await list_files(db, _Grant(project), "nowhere", "")


async def test_a_listing_during_a_live_run_is_stale(door) -> None:
    db, project = door
    run = add_pypsa_eur_run(db, project)

    result = await list_files(db, _Grant(project), "results", "")

    assert (result.stale, result.run_id) == (True, str(run.id))


async def test_materialize_of_a_directory_fetches_each_file_beneath_it(door) -> None:
    db, project = door

    states = await files.materialize(db, project, ["results"])

    assert {s.path: (s.state, s.size) for s in states} == {
        "results/big.nc": ("present", 500),
        "results/small.csv": ("present", 3),
    }
    assert (project_dir(project) / "results/big.nc").read_bytes() == BIG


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

    with pytest.raises(NotFoundError):
        await files.materialize(db, project, ["results/gone.nc"])


@pytest.fixture
def gone_link(door) -> Iterator[None]:
    """A dangling tier link whose blob every source reports gone."""
    _db, project = door
    link = project_dir(project) / "results/gone.nc"
    link.symlink_to(tier_object(Path(tier_root(str(store_dir()))), "f" * 64))

    def gone(_digest: str, _size: int | None) -> Path:
        msg = "This file is no longer on the cluster"
        raise BlobGoneError(msg)

    tree.register_tier_fetcher(gone)
    yield
    tree.register_tier_fetcher(hub.fetch_into_tier)


@pytest.mark.usefixtures("gone_link")
async def test_materialize_of_a_directory_holding_a_gone_blob_fails_blob_gone(
    door,
) -> None:
    db, project = door

    with pytest.raises(BlobGoneError):
        await files.materialize(db, project, ["results"])


async def test_materialize_of_no_file_is_missing(door) -> None:
    db, project = door

    (state,) = await files.materialize(db, project, ["results/none.nc"])

    assert state.state == "missing"


async def test_materialize_file_is_missing_for_a_directory(door) -> None:
    db, project = door

    state = await files.materialize_file(db, project, "results")

    assert state.state == "missing"


async def test_a_live_run_fetches_nothing_and_blocks_what_is_not_on_the_hub(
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
    assert not (project_dir(project) / "results/big.nc").exists()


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


async def test_a_read_of_a_template_path_fills_the_project(unfilled_env) -> None:
    db, _user, project = unfilled_env

    states = await files.materialize(db, project, ["Snakefile"])

    assert [(s.path, s.state) for s in states] == [("Snakefile", "present")]
    assert source_state(db, project) == "filled"
    assert (project_dir(project) / "config" / "config.yaml").exists()


async def test_a_read_of_a_directory_of_the_template_fills_the_project(
    unfilled_env,
) -> None:
    db, _user, project = unfilled_env

    await files.materialize(db, project, ["config"])

    assert source_state(db, project) == "filled"


async def test_a_read_of_a_path_outside_the_template_leaves_it_unfilled(
    unfilled_env,
) -> None:
    db, _user, project = unfilled_env

    await files.materialize(db, project, ["results/out.nc"])

    assert source_state(db, project) == "unfilled"
    assert not (project_dir(project) / "Snakefile").exists()


async def test_minting_a_link_to_a_template_path_fills_the_project(
    unfilled_env,
) -> None:
    db, _user, project = unfilled_env

    link = await mint_url(
        db,
        _Grant(project),
        "Snakefile",
        at="",
        as_="download",
        origin="http://localhost:8001",
        now=1_000_000.0,
    )

    assert link.source == "current"
    assert source_state(db, project) == "filled"


async def test_a_failing_fill_on_a_read_is_a_source_unavailable_error(
    unfilled_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = unfilled_env

    with downloads_fail(monkeypatch), pytest.raises(SourceUnavailableError):
        await files.materialize(db, project, ["Snakefile"])

    assert source_state(db, project) == "unfilled"
