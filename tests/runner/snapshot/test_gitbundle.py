"""Git bundles round-trip shallow and full-history repositories."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import _gitbundle as gitbundle
from tests.support.git import add_worktree, git
from tests.support.gitstate import (
    PIN_BYTES,
    assert_fsck_clean,
    commit_file,
    commit_on_app_ref,
    git_state,
    pinned_clone,
)
from tests.support.nested_repo import commit_gitlink, plant_filter, plant_uploadpack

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


def test_a_restore_leaves_no_maintenance_running(
    tmp_path: Path, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path / "trace"
    user_config = tmp_path / "gitconfig"
    user_config.write_text(f"[trace2]\n\tnormalTarget = {trace}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user_config))

    _round_trip(origin, tmp_path, "dest")

    lines = trace.read_text().splitlines()
    runs = [line for line in lines if "maintenance run" in line]
    assert runs
    assert [line for line in runs if "--no-detach" not in line] == []


def _bumped_gitlink(tmp_path: Path, origin: Path) -> tuple[Path, Path, Path]:
    """Return a planted workdir, a bundle that bumps its gitlink and the marker."""
    dest = tmp_path / "dest"
    shutil.copytree(origin, dest)
    commit_gitlink(dest)
    src = tmp_path / "src"
    shutil.copytree(dest, src)
    (src / "sub" / "f").write_text("two\n")
    git("commit", "-am", "bump", cwd=src / "sub")
    git("commit", "-am", "bump sub", cwd=src)
    bundle = tmp_path / "bump.bundle"
    gitbundle.create_bundle(src, bundle)
    marker = tmp_path / "marker"
    plant_uploadpack(dest, marker)
    plant_filter(dest, marker)
    return dest, bundle, marker


def test_control_plain_fetch_of_a_bumped_gitlink_runs_the_planted_command(
    tmp_path: Path, origin: Path
) -> None:
    dest, bundle, marker = _bumped_gitlink(tmp_path, origin)

    # Exits non-zero after the command ran, so only the marker counts.
    subprocess.run(
        ["git", "fetch", "-q", "--update-head-ok", bundle, "+refs/*:refs/*", "HEAD"],
        cwd=dest,
        check=False,
        capture_output=True,
    )

    assert marker.exists()


def test_restore_runs_nothing_a_nested_repository_names(
    tmp_path: Path, origin: Path
) -> None:
    dest, bundle, marker = _bumped_gitlink(tmp_path, origin)

    gitbundle.restore(dest, bundle, None, None)

    assert not marker.exists()
    assert git("log", "-1", "--format=%s", cwd=dest) == "bump sub"


def _plant_hook(hooks: Path, marker: Path) -> None:
    hooks.mkdir(exist_ok=True)
    hook = hooks / "reference-transaction"
    hook.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
    hook.chmod(0o755)


def test_a_bare_repository_beside_an_empty_git_dir_is_not_read(
    tmp_path: Path, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wd = tmp_path / "bare"
    git("clone", "-q", "--bare", str(origin), str(wd), cwd=tmp_path)
    git("update-ref", "refs/pypsa-app/shallow/x", "HEAD", cwd=wd)
    (wd / ".git").mkdir()
    marker = tmp_path / "marker"
    _plant_hook(wd / "hooks", marker)
    # What `config --get` would answer from without a repository of the workdir.
    user_config = tmp_path / "gitconfig"
    user_config.write_text('[remote "origin"]\n\turl = https://user.example/repo\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user_config))
    # Plain git falls back to the bare repository, so the fixture is live.
    assert git("rev-parse", "--git-dir", cwd=wd) == "."

    assert gitbundle.refs_digest(wd) is None
    assert gitbundle.origin_url(wd) is None
    assert not marker.exists()


def _lose_the_head(repo: Path) -> None:
    (repo / ".git" / "HEAD").unlink()


def _garble_the_branch(repo: Path) -> None:
    (repo / ".git" / "refs" / "heads" / "main").write_text("garbage\n")


def _garble_the_config(repo: Path) -> None:
    (repo / ".git" / "config").write_text("[broken\n")


def _lose_the_objects(repo: Path) -> None:
    shutil.rmtree(repo / ".git" / "objects")
    (repo / ".git" / "objects").mkdir()


def _detach_at_a_missing_commit(repo: Path) -> None:
    (repo / ".git" / "HEAD").write_text("1" * 40 + "\n")


def _point_to_another_repository(repo: Path) -> None:
    (repo / ".git").rename(repo / "elsewhere")
    (repo / ".git").write_text("gitdir: elsewhere\n")


@pytest.mark.parametrize(
    "damage",
    [
        _lose_the_head,
        _garble_the_branch,
        _garble_the_config,
        _lose_the_objects,
        _detach_at_a_missing_commit,
        _point_to_another_repository,
    ],
)
def test_a_repository_that_cannot_be_read_is_an_error_not_a_missing_commit(
    origin: Path, damage: Callable[[Path], None]
) -> None:
    damage(origin)

    with pytest.raises(gitbundle.GitError):
        gitbundle.head_commit(origin)


def test_a_missing_object_is_never_fetched_from_a_configured_remote(
    tmp_path: Path, origin: Path
) -> None:
    (origin / "link").symlink_to("f.txt")
    git("add", "link", cwd=origin)
    git("commit", "-m", "link", cwd=origin)
    blob = git("rev-parse", "HEAD:link", cwd=origin)
    (origin / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    marker = tmp_path / "marker"
    for key, value in {
        "core.repositoryformatversion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.url": "ssh://host.invalid/repo",
        "remote.origin.promisor": "true",
        "core.sshCommand": f"touch {shlex.quote(str(marker))}; false",
    }.items():
        git("config", key, value, cwd=origin)

    with pytest.raises(gitbundle.GitError):
        gitbundle.head_state(origin)
    assert not marker.exists()

    # Control, plain git asks the remote.
    with pytest.raises(subprocess.CalledProcessError):
        git("cat-file", "blob", blob, cwd=origin)
    assert marker.exists()


def test_a_linked_worktree_is_read_only_when_its_git_file_is_followed(
    origin: Path, tmp_path: Path
) -> None:
    linked = add_worktree(origin, tmp_path / "linked")

    assert gitbundle.head_commit(linked, follow_gitfile=True) == git(
        "rev-parse", "HEAD", cwd=origin
    )
    with pytest.raises(gitbundle.GitError):
        gitbundle.head_commit(linked)


def test_a_new_branch_without_a_commit_has_no_head_commit(origin: Path) -> None:
    git("symbolic-ref", "HEAD", "refs/heads/new", cwd=origin)

    assert gitbundle.head_commit(origin) is None


def test_bundling_a_shallow_checkout_runs_no_hook(
    tmp_path: Path, shallow: Path
) -> None:
    marker = tmp_path / "marker"
    _plant_hook(shallow / ".git" / "hooks", marker)
    # Control, plain git runs the hook on a ref update.
    git("update-ref", "refs/heads/control", "HEAD", cwd=shallow)
    assert marker.exists()
    marker.unlink()

    gitbundle.create_bundle(shallow, tmp_path / "a.bundle")

    assert not marker.exists()


def _app_ref_only(repo: Path) -> None:
    commit_on_app_ref(repo, "history", "edited\n")


def _new_branch_at_the_pin(repo: Path) -> None:
    git("switch", "-q", "-c", "work", cwd=repo)


def _commits_branch_and_app_ref(repo: Path) -> None:
    git("switch", "-q", "-c", "work", cwd=repo)
    commit_file(repo, "a.txt", "a\n")
    commit_file(repo, "b.txt", "b\n")
    commit_on_app_ref(repo, "history", "edited\n")


def _detached_commit(repo: Path) -> None:
    git("switch", "-q", "--detach", cwd=repo)
    commit_file(repo, "a.txt", "a\n")


@pytest.mark.parametrize(
    "add",
    [
        _app_ref_only,
        _new_branch_at_the_pin,
        _commits_branch_and_app_ref,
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


def test_a_project_history_restores_with_its_log_without_the_pins_data(
    tmp_path: Path,
) -> None:
    repo, pin = pinned_clone(tmp_path)
    base, thin = tmp_path / "base.bundle", tmp_path / "thin.bundle"
    gitbundle.create_bundle(repo, base)
    git("switch", "-q", "-c", "pypsa-app/study", cwd=repo)
    for name in ("a.txt", "b.txt", "c.txt"):
        commit_file(repo, name, name)
    gitbundle.create_thin_bundle(repo, thin, pin)
    dest = tmp_path / "dest"
    dest.mkdir()

    gitbundle.restore(dest, base, None, None)
    gitbundle.restore(dest, thin, None, None)

    log = git("log", "--format=%H %s", cwd=repo)
    assert git("log", "--format=%H %s", cwd=dest) == log
    assert len(log.splitlines()) == 4
    assert git("symbolic-ref", "HEAD", cwd=dest) == "refs/heads/pypsa-app/study"
    assert thin.stat().st_size < PIN_BYTES / 10


@pytest.mark.parametrize(
    "damaged", ["0" * 39 + "1\n", "garbage\n"], ids=["missing-commit", "garbled"]
)
def test_a_damaged_app_ref_is_an_error(origin: Path, damaged: str) -> None:
    git("update-ref", "refs/pypsa-app/history", "HEAD", cwd=origin)
    (origin / ".git" / "refs" / "pypsa-app" / "history").write_text(damaged)

    with pytest.raises(gitbundle.GitError):
        gitbundle.head_state(origin, "refs/pypsa-app/history")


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


@pytest.fixture
def older_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git without the options that 2.43 added."""
    old = tmp_path / "bin" / "git"
    old.parent.mkdir()
    real = shlex.quote(str(shutil.which("git")))
    old.write_text(
        f'#!/bin/sh\ncase "$*" in *--exists*) exit 129;; esac\nexec {real} "$@"\n'
    )
    old.chmod(0o755)
    monkeypatch.setenv("PATH", f"{old.parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.usefixtures("older_git")
def test_a_missing_app_ref_reads_head_on_a_git_without_newer_options(
    origin: Path,
) -> None:
    found = gitbundle.head_commit(origin, "refs/pypsa-app/history")

    assert found == git("rev-parse", "HEAD", cwd=origin)


@pytest.mark.usefixtures("older_git")
def test_a_new_branch_has_no_head_commit_on_a_git_without_newer_options(
    origin: Path,
) -> None:
    git("symbolic-ref", "HEAD", "refs/heads/new", cwd=origin)

    assert gitbundle.head_commit(origin) is None
