"""Read-only git module, contracted against real fixture repos.

Each test builds an origin repo, clones it into the project workdir, and
drives the module the way the routes do. Nothing here touches a real working
tree the module isn't allowed to mutate.
"""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import run_git
from pypsa_app.backend.workdir.git import (
    ChangedFile,
    anchor_ref,
    checkout_commit,
    commit_tree_of,
    current_branch,
    diff_summary,
    head_sha_at,
    origin_url,
    show_file,
    snapshot_tree,
)
from pypsa_app.backend.workdir.paths import app_dir, has_workflow, project_dir
from tests.support.git import clone_seeded, git
from tests.support.nested_repo import commit_gitlink, plant_filter
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def project(tmp_path: Path) -> tuple[Project, Path]:
    """A project whose workdir is a clone of a small origin repo."""
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    proj = Project(id=uuid.uuid4(), name="p", workflow_sha="a" * 40)
    wd = clone_seeded(
        proj,
        tmp_path,
        {
            "Snakefile": "rule all:\n    shell: 'echo hi'\n",
            "config.yaml": "scenario: base\nyears:\n  - 2030\n",
            ".gitignore": "results/\nresources/\n.snakemake/\n",
        },
    )
    return proj, wd


def test_project_without_a_checkout() -> None:
    proj = Project(id=uuid.uuid4(), name="p")

    assert has_workflow(proj) is False
    assert current_branch(proj) is None


def test_snapshot_keeps_tracked_files_that_an_ignore_rule_matches(
    project: tuple[Project, Path],
) -> None:
    """pypsa-eur tracks data/*.csv under an ignored data/, and so must the snapshot."""
    proj, wd = project
    (wd / "data").mkdir()
    (wd / "data" / "costs.csv").write_text("tech,cost\nwind,1\n")
    (wd / ".gitignore").write_text("results/\nresources/\n.snakemake/\n/data/*\n")
    git("add", "-f", "data/costs.csv", ".gitignore", cwd=wd)
    git("commit", "-m", "track a csv under an ignored dir", cwd=wd)
    head_tree = commit_tree_of(proj, "HEAD")

    assert snapshot_tree(proj) == head_tree

    # Still a working tree: an edit to that file shows, an untracked one there does not.
    (wd / "data" / "costs.csv").write_text("tech,cost\nwind,2\n")
    (wd / "data" / "scratch.csv").write_text("ignored\n")
    snap = snapshot_tree(proj)
    assert [(f.path, f.status) for f in diff_summary(proj, head_tree, snap)] == [
        ("data/costs.csv", "modified")
    ]


@pytest.mark.parametrize("name", ["sub", "s\rb"], ids=["plain", "carriage-return"])
def test_snapshot_runs_no_filter_of_a_nested_repository(
    project: tuple[Project, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    proj, wd = project
    commit_gitlink(wd, name)
    marker = tmp_path / "ran"
    plant_filter(wd, marker, name)
    # Control, a plain throwaway-index snapshot does run it.
    with monkeypatch.context() as patch:
        patch.setenv("GIT_INDEX_FILE", str(tmp_path / "index"))
        git("read-tree", "HEAD", cwd=wd)
        git("add", "-A", cwd=wd)
    assert marker.exists()
    marker.unlink()

    snapshot_tree(proj)

    assert not marker.exists()


def test_snapshot_keeps_the_pin_of_an_uninitialised_submodule(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    commit_gitlink(wd)
    shutil.rmtree(wd / "sub")
    (wd / "sub").mkdir()

    assert snapshot_tree(proj) == commit_tree_of(proj, "HEAD")


def test_snapshot_reports_a_deleted_submodule_folder(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    commit_gitlink(wd)
    shutil.rmtree(wd / "sub")

    snap = snapshot_tree(proj)

    changes = diff_summary(proj, commit_tree_of(proj, "HEAD"), snap)
    assert [(c.path, c.status) for c in changes] == [("sub", "deleted")]


@pytest.mark.parametrize(("pin", "link"), [("sub", "sub"), ("vendor/sub", "vendor")])
def test_snapshot_reports_a_submodule_folder_behind_a_symlink(
    project: tuple[Project, Path], tmp_path: Path, pin: str, link: str
) -> None:
    proj, wd = project
    (wd / pin).parent.mkdir(exist_ok=True)
    commit_gitlink(wd, pin)
    (wd / link).rename(tmp_path / "moved")
    (wd / link).symlink_to(tmp_path / "moved")

    snap = snapshot_tree(proj)

    changes = diff_summary(proj, commit_tree_of(proj, "HEAD"), snap)
    assert [(c.path, c.status) for c in changes] == [(pin, "deleted")]


def test_snapshot_adds_no_gitlink_for_an_untracked_nested_repository(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    nested = wd / "nested"
    nested.mkdir()
    git("init", cwd=nested)
    git("commit", "--allow-empty", "-m", "nested", cwd=nested)

    assert snapshot_tree(proj) == commit_tree_of(proj, "HEAD")


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "untracked"])
def test_snapshot_passes_over_a_nested_repository_without_a_commit(
    project: tuple[Project, Path], *, pinned: bool
) -> None:
    proj, wd = project
    if pinned:
        commit_gitlink(wd)
        shutil.rmtree(wd / "sub")
    (wd / "sub").mkdir()
    git("init", cwd=wd / "sub")
    (wd / "config.yaml").write_text("scenario: high\n")

    snap = snapshot_tree(proj)

    changes = diff_summary(proj, commit_tree_of(proj, "HEAD"), snap)
    assert [(c.path, c.status) for c in changes] == [("config.yaml", "modified")]


@pytest.mark.parametrize("committed", [True, False], ids=["commit", "no-commit"])
def test_snapshot_reads_a_file_replaced_by_a_nested_repository_as_deleted(
    project: tuple[Project, Path], *, committed: bool
) -> None:
    proj, wd = project
    (wd / "config.yaml").unlink()
    (wd / "config.yaml").mkdir()
    git("init", cwd=wd / "config.yaml")
    if committed:
        git("commit", "--allow-empty", "-m", "nested", cwd=wd / "config.yaml")

    snap = snapshot_tree(proj)

    changes = diff_summary(proj, commit_tree_of(proj, "HEAD"), snap)
    assert [(c.path, c.status) for c in changes] == [("config.yaml", "deleted")]


def test_snapshot_takes_plain_files_in_place_of_a_submodule(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    commit_gitlink(wd)
    shutil.rmtree(wd / "sub" / ".git")

    snap = snapshot_tree(proj)

    changes = diff_summary(proj, commit_tree_of(proj, "HEAD"), snap)
    assert [(c.path, c.status) for c in changes] == [
        ("sub", "deleted"),
        ("sub/f", "added"),
    ]


def test_snapshot_drops_a_nested_pin_whose_parent_became_a_file(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    commit_gitlink(wd)
    pin = git("rev-parse", "HEAD:sub", cwd=wd)
    git("update-index", "--add", "--cacheinfo", f"160000,{pin},vendor/sub", cwd=wd)
    git("commit", "-m", "nested pin", cwd=wd)
    (wd / "vendor").write_text("a file\n")

    snap = snapshot_tree(proj)

    assert show_file(proj, snap, "vendor") == "a file\n"


def _modify(wd: Path) -> None:
    (wd / "config.yaml").write_text("scenario: high\nyears:\n  - 2030\n  - 2040\n")


def _add(wd: Path) -> None:
    (wd / "new.txt").write_text("hello\nworld\n")


def _delete(wd: Path) -> None:
    (wd / "Snakefile").unlink()


def _rename(wd: Path) -> None:
    (wd / "Snakefile").rename(wd / "Snakefile.moved")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            _modify,
            ChangedFile(
                "config.yaml", "modified", additions=2, deletions=1, old_path=None
            ),
        ),
        (
            _add,
            ChangedFile("new.txt", "added", additions=2, deletions=0, old_path=None),
        ),
        (
            _delete,
            ChangedFile(
                "Snakefile", "deleted", additions=0, deletions=2, old_path=None
            ),
        ),
        (
            _rename,
            ChangedFile("Snakefile.moved", "renamed", 0, 0, old_path="Snakefile"),
        ),
    ],
    ids=["modified", "added", "deleted", "renamed"],
)
def test_a_change_reports_its_status_and_counts(
    project: tuple[Project, Path], change, expected: ChangedFile
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    change(wd)

    snap = snapshot_tree(proj)
    changes = diff_summary(proj, head_tree, snap)

    assert changes == [expected]


def test_gitignored_file_stays_out_of_tree(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "results").mkdir()
    (wd / "results" / "net.nc").write_text("ignored output")

    snap = snapshot_tree(proj)

    assert snap == head_tree
    assert show_file(proj, snap, "results/net.nc") is None


def test_app_dir_and_top_level_symlink_stay_out(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    control = app_dir(proj)
    control.mkdir()
    (control / ".proj").write_text("12345")
    (control / "snkmt.db").write_text("stale")
    (control / "project.json").write_text("{}")
    shared = wd.parent / "shared_cutouts"
    shared.mkdir()
    (wd / "cutouts").symlink_to(shared)

    snap = snapshot_tree(proj)

    assert snap == head_tree
    assert diff_summary(proj, head_tree, snap) == []


def test_show_file_at_pinned_sha_and_missing_path(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project

    content = show_file(proj, "HEAD", "config.yaml")
    assert content == "scenario: base\nyears:\n  - 2030\n"
    assert show_file(proj, "HEAD", "does/not/exist.txt") is None


def test_anchor_ref_keeps_snapshot_tree_alive_across_gc(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    (wd / "config.yaml").write_text("scenario: gc-test\n")
    snap = snapshot_tree(proj)
    assert git("cat-file", "-t", snap, cwd=wd) == "tree"

    anchor_ref(proj, "snap-1", snap)
    git("gc", "--prune=now", cwd=wd)

    assert git("cat-file", "-t", snap, cwd=wd) == "tree"


def test_git_failure_surfaces_as_git_error(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project

    with pytest.raises(UnprocessableError):
        commit_tree_of(proj, "no-such-committish")


def test_a_registered_project_reads_its_own_directory(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    # The same checkout, reached through Project.path instead of the id-keyed dir.
    _proj, wd = project
    registered = Project(id=uuid.uuid4(), name="r", path=str(wd))

    assert has_workflow(registered) is True
    assert current_branch(registered) == "main"
    assert project_dir(registered) == wd


def test_current_branch_returns_the_branch_name(project: tuple[Project, Path]) -> None:
    proj, wd = project

    assert current_branch(proj) == git("rev-parse", "--abbrev-ref", "HEAD", cwd=wd)


def test_current_branch_is_none_when_detached(project: tuple[Project, Path]) -> None:
    proj, wd = project
    git("checkout", "--detach", "HEAD", cwd=wd)

    assert current_branch(proj) is None


# --- path-based helpers, for registration before a row exists -------------


def test_head_sha_at_reads_a_repo_by_path(project: tuple[Project, Path]) -> None:
    _proj, wd = project

    assert head_sha_at(wd) == git("rev-parse", "HEAD", cwd=wd)


def test_head_sha_at_is_none_for_a_non_repo(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()

    assert head_sha_at(plain) is None


def test_checkout_commit_reads_the_commit(project: tuple[Project, Path]) -> None:
    _proj, wd = project

    assert checkout_commit(wd) == git("rev-parse", "HEAD", cwd=wd)


def test_a_damaged_checkout_never_reads_as_its_parent_repository(
    project: tuple[Project, Path],
) -> None:
    _proj, wd = project
    nested = wd / "nested"
    nested.mkdir()
    git("init", "-b", "main", cwd=nested)
    (nested / ".git" / "HEAD").write_text("")
    # Control, plain git finds the parent.
    assert git("rev-parse", "HEAD", cwd=nested) == git("rev-parse", "HEAD", cwd=wd)

    assert head_sha_at(nested) is None
    with pytest.raises(UnprocessableError, match="git state could not be read"):
        checkout_commit(nested)


def test_checkout_commit_never_climbs_to_a_parent_repo(
    project: tuple[Project, Path],
) -> None:
    _proj, wd = project
    (wd / "nested").mkdir()

    assert checkout_commit(wd / "nested") is None


def test_checkout_commit_is_none_without_a_commit(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    git("init", "-b", "main", cwd=empty)

    assert checkout_commit(empty) is None


def test_checkout_commit_is_none_for_a_bare_repo_beside_an_empty_git_dir(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    _proj, wd = project
    bare = tmp_path / "bare"
    git("clone", "--bare", str(wd), str(bare), cwd=tmp_path)
    git("config", "core.bare", "false", cwd=bare)
    git("config", "core.worktree", str(bare), cwd=bare)
    (bare / ".git").mkdir()

    assert checkout_commit(bare) is None


def test_origin_url_reads_the_remote_by_path(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    _proj, wd = project

    assert origin_url(wd) == str(tmp_path / "origin")


def test_origin_url_is_none_without_a_remote(tmp_path: Path) -> None:
    solo = tmp_path / "solo"
    solo.mkdir()
    git("init", "-b", "main", cwd=solo)

    assert origin_url(solo) is None


def test_host_git_ignores_a_planted_fsmonitor_and_hooks(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    """Config and hooks planted in `.git/` never execute on the host."""
    proj, wd = project
    fsmonitor_marker = tmp_path / "fsmonitor-fired"
    hook_marker = tmp_path / "hook-fired"
    git("config", "core.fsmonitor", f"touch {fsmonitor_marker}; false", cwd=wd)
    hooks = wd / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("post-index-change", "pre-commit"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch {hook_marker}\n")
        hook.chmod(0o755)
    (wd / "config.yaml").write_text("scenario: planted\n")

    run_git(["status", "--porcelain"], cwd=wd)
    run_git(["diff"], cwd=wd)
    snapshot_tree(proj)
    run_git(["add", "-A"], cwd=wd)
    run_git(["commit", "-m", "edit"], cwd=wd)

    assert not fsmonitor_marker.exists()
    assert not hook_marker.exists()


def test_host_git_hardening_keeps_caller_config_entries(
    project: tuple[Project, Path],
) -> None:
    _, wd = project
    env = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.https://example.com/.extraheader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic abc",
        "GIT_CONFIG_KEY_1": "core.fsmonitor",
        "GIT_CONFIG_VALUE_1": "true",
    }

    header = run_git(
        ["config", "--get", "http.https://example.com/.extraheader"], cwd=wd, env=env
    )
    fsmonitor = run_git(["config", "--get", "core.fsmonitor"], cwd=wd, env=env)
    hooks_path = run_git(["config", "--get", "core.hooksPath"], cwd=wd, env=env)

    assert header.stdout.strip() == "Authorization: Basic abc"
    assert fsmonitor.stdout.strip() == "false"
    assert hooks_path.stdout.strip() == "/dev/null"
