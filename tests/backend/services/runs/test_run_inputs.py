"""collect_inputs: the data files a run reads that its commit does not hold."""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs.inputs import (
    InputFile,
    _bounded_hasher,
    collect_inputs,
)
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from runner.plugin.pypsa_app_snapshot._walk import tier_object
from runner.sitetier import tier_root
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.sweep import sha
from tests.support.workdir import link_cached_output, put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def _file(path: str, data: bytes) -> InputFile:
    return InputFile(path, len(data), sha(data), None)


@pytest.fixture
def world(registered_env) -> tuple[Session, Project]:
    db, _user, project = registered_env
    project.model_id = "pypsa-eur"
    db.commit()
    return db, project


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Server mode, the only one with snapshots."""
    for _ in hub_bucket(monkeypatch):
        yield


def _commit(project: Project, *paths: str) -> None:
    root = project_dir(project)
    git("add", *paths, cwd=root)
    git("commit", "-qm", "init", cwd=root)


def _paths(project: Project, config_text: str | None = None) -> list[str]:
    return [f.path for f in collect_inputs(project, config_text)]


def test_an_untracked_file_is_listed_and_a_tracked_one_is_not(world) -> None:
    _db, project = world
    put_file(project, "Snakefile", b"rule all:\n")
    _commit(project, "Snakefile")
    put_file(project, "data/costs.csv", b"costs")

    assert collect_inputs(project, None) == [_file("data/costs.csv", b"costs")]


def test_outputs_logs_and_app_state_are_left_out(world) -> None:
    _db, project = world
    settings_override(store={"exclude_patterns": ["*.tmp"]})
    for path in (
        "resources/kept.csv",
        "data/logs",
        "data/katalog/costs.csv",
        "katalog/base/networks/solved.nc",
        "katalog/base/config.yaml",
        "a.tmp",
        "runs/2030/demand.nc",
        "runs/12345678-1234-1234-1234-123456789012/config.yaml",
        "logs/run.log",
        "benchmarks/b.tsv",
        ".snakemake/log/a.log",
        ".pypsa-app/notes.md",
        "data/net.record/part",
        "results/old/networks/solved.nc",
        "results/shared.csv",
    ):
        put_file(project, path)

    assert _paths(project) == [
        "data/katalog/costs.csv",
        "data/logs",
        "resources/kept.csv",
        "runs/2030/demand.nc",
    ]


def test_only_the_runs_own_result_folder_is_listed(world) -> None:
    _db, project = world
    put_file(project, "results/mine/networks/base.nc")
    put_file(project, "results/other/networks/base.nc")
    put_file(project, "results/summary.csv")
    put_file(project, "results/pre/mine/x.csv")

    assert _paths(project, "run:\n  name: mine\n") == ["results/mine/networks/base.nc"]
    assert _paths(project, "run:\n  name: mine\n  prefix: pre\n") == [
        "results/pre/mine/x.csv"
    ]
    assert _paths(project, "run:\n  name: [a, b]\n") == []


def test_a_file_over_the_size_limit_is_refused_by_name(world) -> None:
    _db, project = world
    # Sparse, so it takes no disk, and refused before a byte is read.
    os.truncate(put_file(project, "data/big.bin"), (100 << 30) + 1)

    with pytest.raises(ProjectFileError, match=r"'data/big\.bin' is larger"):
        collect_inputs(project, None)


def test_hashing_past_the_deadline_is_refused(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, project = world
    path = put_file(project, "data/a.csv", b"a")
    hasher = _bounded_hasher()
    with path.open("rb") as file:
        assert hasher(file, "data/a.csv") == sha(b"a")
    late = time.monotonic() + 121
    monkeypatch.setattr(time, "monotonic", lambda: late)

    with (
        path.open("rb") as file,
        pytest.raises(UnavailableError, match="took too long"),
    ):
        hasher(file, "data/a.csv")


def test_links_give_the_blobs_hash_or_the_reason_without_one(
    world, tmp_path: Path
) -> None:
    _db, project = world
    # The name alone says the hash, so a blob with other bytes shows it is not read.
    digest = sha(b"original")
    blob = tier_object(Path(tier_root(str(store_dir()))), digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"other bytes")
    link_cached_output(project, "data/cached.nc", blob)
    outside = tmp_path / "outside"
    outside.mkdir()
    link_cached_output(project, "data/external", outside)

    assert collect_inputs(project, None) == [
        InputFile("data/cached.nc", len(b"other bytes"), digest, None),
        InputFile("data/external", None, None, "outside_root"),
    ]


def test_a_name_that_is_not_utf8_is_listed_as_invalid(world) -> None:
    _db, project = world
    try:
        (project_dir(project) / os.fsdecode(b"bad\xff.csv")).write_bytes(b"x")
    except OSError:
        pytest.skip("the file system takes UTF-8 names alone")

    assert collect_inputs(project, None) == [
        InputFile("bad\ufffd.csv", None, None, "invalid")
    ]


@pytest.mark.usefixtures("bucket")
def test_a_retrieved_row_the_cluster_never_delivered_is_listed(world) -> None:
    db, project = world
    cutout = put_file(project, "cutouts/europe.nc", b"cutout")
    put_file(project, "resources/gone.csv", b"gone")
    put_file(project, "cutouts/kept.nc", b"kept")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    hub.publish_project(project.id)
    cutout.unlink()
    (project_dir(project) / "resources/gone.csv").unlink()

    assert collect_inputs(project, None) == [
        _file("cutouts/europe.nc", b"cutout"),
        _file("cutouts/kept.nc", b"kept"),
    ]


@pytest.mark.usefixtures("bucket")
def test_a_deleted_retrieved_file_of_a_provisioned_project_is_not_listed(
    store_env,
) -> None:
    db, _user, project = store_env
    project.model_id = "pypsa-eur"
    deleted = put_file(project, "cutouts/deleted.nc", b"deleted")
    absent = put_file(project, "cutouts/absent.nc", b"absent")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    hub.publish_project(project.id)
    deleted.unlink()
    absent.unlink()
    # The hub's tier holds what a rebuild placed, so not the absent row's blob.
    hub.fetch_into_tier(sha(b"deleted"), None)

    assert collect_inputs(project, None) == [_file("cutouts/absent.nc", b"absent")]


@pytest.mark.usefixtures("bucket")
def test_a_retrieved_file_delivered_during_the_walk_is_listed(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    cutout = put_file(project, "cutouts/europe.nc", b"cutout")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    hub.publish_project(project.id)
    cutout.unlink()
    scandir = os.scandir

    def deliver_after_the_listing(path):
        if not os.path.samefile(path, cutout.parent):  # noqa: PTH121 takes an fd
            return scandir(path)
        with scandir(path) as it:
            listed = list(it)
        put_file(project, "cutouts/europe.nc", b"cutout")
        return contextlib.nullcontext(listed)

    monkeypatch.setattr(os, "scandir", deliver_after_the_listing)

    assert collect_inputs(project, None) == [_file("cutouts/europe.nc", b"cutout")]
