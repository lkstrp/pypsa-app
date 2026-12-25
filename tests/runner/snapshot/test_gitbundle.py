"""Git bundles round-trip shallow and full-history repositories."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import _gitbundle as gitbundle
from tests.support.git import git
from tests.support.gitstate import (
    anchor_tree,
    assert_fsck_clean,
    commit_file,
    git_state,
    pinned_clone,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    path = tmp_path / "origin"
    path.mkdir()
    git("init", "-b", "main", cwd=path)
    for n in (1, 2):
        (path / "f.txt").write_text(f"v{n}\n")
        git("add", ".", cwd=path)
        git("commit", "-m", f"c{n}", cwd=path)
    return path


@pytest.fixture
def shallow(tmp_path: Path, origin: Path) -> Path:
    wd = tmp_path / "shallow"
    git("clone", "-q", "--depth=1", origin.as_uri(), str(wd), cwd=tmp_path)
    return wd


def _round_trip(src: Path, tmp_path: Path, name: str) -> Path:
    bundle = tmp_path / f"{name}.bundle"
    gitbundle.create_bundle(src, bundle)
    dest = tmp_path / name
    dest.mkdir()
    gitbundle.restore(dest, bundle, None, None)
    # `restore` rebuilds the index only. Materialise places the files.
    git("checkout-index", "-a", cwd=dest)
    return dest


def test_shallow_checkout_restores_with_head_and_clean_status(
    tmp_path: Path, shallow: Path
) -> None:
    dest = _round_trip(shallow, tmp_path, "r1")

    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=shallow)
    assert git("status", "--porcelain", cwd=dest) == ""
    assert (dest / ".git" / "shallow").read_text() == (
        shallow / ".git" / "shallow"
    ).read_text()


def test_commit_on_restored_shallow_repo_round_trips_again(
    tmp_path: Path, shallow: Path
) -> None:
    dest = _round_trip(shallow, tmp_path, "r1")
    (dest / "g.txt").write_text("new\n")
    git("add", ".", cwd=dest)
    git("commit", "-m", "c3", cwd=dest)

    again = _round_trip(dest, tmp_path, "r2")

    assert git("rev-parse", "HEAD", cwd=again) == git("rev-parse", "HEAD", cwd=dest)
    assert git("status", "--porcelain", cwd=again) == ""


def test_full_history_round_trips_without_shallow_refs(
    tmp_path: Path, origin: Path
) -> None:
    dest = _round_trip(origin, tmp_path, "full")

    assert git("rev-list", "--count", "HEAD", cwd=dest) == "2"
    assert git("for-each-ref", "refs/pypsa-app/", cwd=origin) == ""
    assert not (dest / ".git" / "shallow").exists()


def test_bundling_a_shallow_repo_leaves_its_refs_alone(
    tmp_path: Path, shallow: Path
) -> None:
    before = git("for-each-ref", cwd=shallow)

    gitbundle.create_bundle(shallow, tmp_path / "a.bundle")

    assert git("for-each-ref", cwd=shallow) == before


def test_stale_shallow_refs_are_dropped_and_digest_tracks_shallow(
    tmp_path: Path, shallow: Path
) -> None:
    dest = _round_trip(shallow, tmp_path, "r1")
    before = gitbundle.refs_digest(dest)
    assert git("for-each-ref", "refs/pypsa-app/shallow/", cwd=dest)
    origin = git("remote", "get-url", "origin", cwd=shallow)
    git("fetch", "-q", "--unshallow", origin, cwd=dest)

    gitbundle.create_bundle(dest, tmp_path / "b.bundle")

    assert git("for-each-ref", "refs/pypsa-app/shallow/", cwd=dest) == ""
    assert gitbundle.refs_digest(dest) != before


def test_refs_digest_of_shallow_repo_is_stable_across_create_bundle(
    tmp_path: Path, shallow: Path
) -> None:
    before = gitbundle.refs_digest(shallow)

    gitbundle.create_bundle(shallow, tmp_path / "a.bundle")

    assert gitbundle.refs_digest(shallow) == before


def test_restore_fills_the_empty_git_dir_a_tool_vm_leaves(
    tmp_path: Path, shallow: Path
) -> None:
    bundle = tmp_path / "a.bundle"
    gitbundle.create_bundle(shallow, bundle)
    dest = tmp_path / "vm"
    (dest / ".git").mkdir(parents=True)

    gitbundle.restore(dest, bundle, None, None)

    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=shallow)


def test_a_full_bundle_unshallows_a_shallow_workdir(
    tmp_path: Path, origin: Path, shallow: Path
) -> None:
    bundle = tmp_path / "full.bundle"
    gitbundle.create_bundle(origin, bundle)

    gitbundle.restore(shallow, bundle, None, None)

    assert git("rev-list", "--count", "HEAD", cwd=shallow) == "2"
    assert gitbundle.refs_digest(shallow) == gitbundle.refs_digest(origin)


def _anchor_only(repo: Path) -> None:
    anchor_tree(repo, "turn-1", "edited\n")


def _new_branch_at_the_pin(repo: Path) -> None:
    git("switch", "-q", "-c", "work", cwd=repo)


def _commits_branch_and_anchor(repo: Path) -> None:
    git("switch", "-q", "-c", "work", cwd=repo)
    commit_file(repo, "a.txt", "a\n")
    commit_file(repo, "b.txt", "b\n")
    anchor_tree(repo, "turn-1", "edited\n")


def _detached_commit(repo: Path) -> None:
    git("switch", "-q", "--detach", cwd=repo)
    commit_file(repo, "a.txt", "a\n")


@pytest.mark.parametrize(
    "add",
    [
        _anchor_only,
        _new_branch_at_the_pin,
        _commits_branch_and_anchor,
        _detached_commit,
    ],
)
def test_a_thin_bundle_on_its_base_restores_the_same_repository(
    tmp_path: Path, add: Callable[[Path], None]
) -> None:
    repo, pin = pinned_clone(tmp_path)
    base, thin = tmp_path / "base.bundle", tmp_path / "thin.bundle"
    gitbundle.create_bundle(repo, base)
    add(repo)

    gitbundle.create_thin_bundle(repo, thin, pin)
    dest = tmp_path / "dest"
    dest.mkdir()
    gitbundle.restore(dest, base, None, None)
    gitbundle.restore(dest, thin, None, None)

    assert git_state(dest) == git_state(repo)
    assert_fsck_clean(dest)
    assert thin.stat().st_size < base.stat().st_size / 10


def test_a_ref_only_the_base_has_is_gone_after_the_thin_restore(tmp_path: Path) -> None:
    repo, pin = pinned_clone(tmp_path)
    git("update-ref", "refs/pypsa-app/old", pin, cwd=repo)
    base, thin = tmp_path / "base.bundle", tmp_path / "thin.bundle"
    gitbundle.create_bundle(repo, base)
    git("update-ref", "-d", "refs/pypsa-app/old", cwd=repo)
    commit_file(repo, "a.txt", "a\n")
    gitbundle.create_thin_bundle(repo, thin, pin)
    dest = tmp_path / "dest"
    dest.mkdir()

    gitbundle.restore(dest, base, None, None)
    assert git("for-each-ref", "refs/pypsa-app/old", cwd=dest)
    gitbundle.restore(dest, thin, None, None)

    assert git("for-each-ref", "refs/pypsa-app/old", cwd=dest) == ""


def test_a_failed_thin_bundle_leaves_no_file(tmp_path: Path) -> None:
    repo, _pin = pinned_clone(tmp_path)
    out = tmp_path / "out"

    with pytest.raises(gitbundle.GitError):
        gitbundle.create_thin_bundle(repo, out / "thin.bundle", "0" * 39 + "1")

    assert not out.exists() or list(out.iterdir()) == []
