"""The git history of a project, read back with git."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import restore_paths
from tests.support.git import (
    add_worktree,
    block_app_ref,
    checkout_state,
    clone_seeded,
    git,
    history_ref_of,
    parents_of,
    user_commit,
)
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path

ADA = history.Identity("Ada", "ada@example.org")
FILES = {
    "Snakefile": "rule all:\n",
    "config.yaml": "scenario: base\n",
    "notes.md": "one\ntwo\nthree\nfour\n",
    ".gitignore": "results/\n",
}


def _project(tmp_path: Path, **fields: object) -> tuple[Project, Path]:
    settings_override(
        mode="server",
        app={"projects_root": str(tmp_path / "projects")},
        store={"local_dir": str(tmp_path / "store")},
    )
    project = Project(id=uuid.UUID(int=7), name="My Study: 2030!", **fields)
    return project, clone_seeded(project, tmp_path, FILES)


@pytest.fixture
def owned(tmp_path: Path) -> tuple[Project, Path]:
    return _project(tmp_path, workflow_sha="a" * 40)


@pytest.fixture
def registered(tmp_path: Path) -> tuple[Project, Path]:
    return _project(tmp_path, path=str(tmp_path / "mine"))


def _commit(
    project: Project,
    paths: set[str] | None = None,
    subject: str = "change",
    *trailers: tuple[str, str],
) -> str | None:
    return history.commit_paths(
        project, paths, author=ADA, subject=subject, trailers=list(trailers)
    )


def test_the_first_commit_creates_the_branch_and_leaves_status_clean(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")
    (wd / "new.txt").write_text("new\n")
    (wd / "results").mkdir()
    (wd / "results" / "out.csv").write_text("1\n")

    sha = _commit(project, subject="raise the scenario")

    assert git("symbolic-ref", "HEAD", cwd=wd) == "refs/heads/pypsa-app/my-study-2030"
    assert git("rev-parse", "HEAD", cwd=wd) == sha == history.tip(project)
    assert git("rev-parse", "HEAD^", cwd=wd) == pin
    assert git("status", "--porcelain", cwd=wd) == ""
    log = git("log", "-1", "--format=%an <%ae>|%cn <%ce>|%s", cwd=wd)
    assert log == (
        "Ada <ada@example.org>|pypsa-app <pypsa-app@localhost>|raise the scenario"
    )
    changed = git("diff", "--name-only", pin, sha, cwd=wd).splitlines()
    assert changed == ["config.yaml", "new.txt"]
    assert history.history_ref(project) is None


def test_a_rename_moves_the_branch(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    (wd / "config.yaml").write_text("scenario: high\n")
    first = _commit(project)
    project.name = "Übersicht " + "x" * 60
    (wd / "config.yaml").write_text("scenario: low\n")

    second = _commit(project)

    branch = "pypsa-app/bersicht-" + "x" * 39
    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == branch
    branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=wd)
    assert branches.splitlines() == ["main", branch]
    assert git("rev-parse", f"{second}^", cwd=wd) == first


def test_a_name_without_letters_falls_back_to_the_id(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    project.name = "???"
    (wd / "config.yaml").write_text("scenario: high\n")

    _commit(project)

    head = git("symbolic-ref", "--short", "HEAD", cwd=wd)
    assert head == "pypsa-app/project-00000000"


def test_an_ignored_file_the_users_commit_tracks_reaches_the_history(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    (wd / "results").mkdir()
    (wd / "results" / "kept.csv").write_text("1\n")
    (wd / "results" / "other.csv").write_text("1\n")
    git("add", "-f", "results/kept.csv", cwd=wd)
    git("commit", "-qm", "keep a result", cwd=wd)

    assert history.pending_paths(project) == {"results/kept.csv"}
    sha = _commit(project)

    assert git("show", f"{sha}:results/kept.csv", cwd=wd) == "1"


def test_no_change_makes_no_commit(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)

    assert _commit(project) is None
    assert _commit(project, {"config.yaml", "absent"}) is None
    assert history.pending_paths(project) == set()
    assert git("rev-parse", "HEAD", cwd=wd) == pin
    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == "main"


def test_a_path_subset_leaves_the_rest_pending(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    (wd / "config.yaml").write_text("scenario: high\n")
    (wd / "notes.md").rename(wd / "read me.md")
    (wd / "Snakefile").unlink()
    (wd / "Snakefile").mkdir()
    (wd / "Snakefile" / "rules.smk").write_text("rule b:\n")
    everything = history.pending_paths(project)
    assert everything == {
        "config.yaml",
        "notes.md",
        "read me.md",
        "Snakefile",
        "Snakefile/rules.smk",
    }
    mine = {"notes.md", "read me.md", "Snakefile", "Snakefile/rules.smk"}

    sha = _commit(project, mine)

    committed = git(
        "diff", "--no-renames", "--name-only", f"{sha}^", str(sha), cwd=wd
    ).splitlines()
    assert set(committed) == mine
    assert history.pending_paths(project) == {"config.yaml"}
    assert git("status", "--porcelain", cwd=wd) == "M config.yaml"


def test_a_registered_folder_moves_the_app_ref_alone(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    base = git("rev-parse", "HEAD", cwd=wd)
    (wd / "notes.md").write_text("staged\n")
    git("add", "notes.md", cwd=wd)
    index = (wd / ".git" / "index").read_bytes()
    heads = git("for-each-ref", "refs/heads", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")

    first = _commit(project)
    (wd / "config.yaml").write_text("scenario: low\n")
    second = _commit(project)

    ref = history_ref_of(project.id)
    assert history.history_ref(project) == ref
    assert history.seen_head_ref(project) == ref.removesuffix("history") + "head"
    assert (wd / ".git" / "index").read_bytes() == index
    assert git("for-each-ref", "refs/heads", cwd=wd) == heads
    assert git("symbolic-ref", "HEAD", cwd=wd) == "refs/heads/main"
    assert git("rev-parse", "HEAD", cwd=wd) == base
    assert history.tip(project) == second
    assert git("rev-parse", ref, cwd=wd) == second
    assert git("log", "--format=%H", str(second), cwd=wd).split() == [
        second,
        first,
        base,
    ]


def test_a_users_own_commit_shows_as_a_change_against_the_app_ref(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    (wd / "notes.md").write_text("mine\n")
    git("commit", "-am", "my own work", cwd=wd)

    assert history.pending_paths(project) == {"notes.md"}


def _see(project: Project) -> None:
    head = history.outside_head(project)
    assert head is not None
    history.commit_outside(project, head, keep=set(), author=ADA)


def _changed(wd: Path, commit: str) -> list[str]:
    diff = ("diff", "--name-status", "--no-renames", f"{commit}^1", commit)
    return git(*diff, cwd=wd).splitlines()


def test_the_first_sight_of_a_head_only_records_it(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    base = git("rev-parse", "HEAD", cwd=wd)

    assert history.outside_head(project) == base
    _see(project)

    assert history.outside_head(project) is None
    assert history.tip(project) == base
    assert git("rev-parse", history.seen_head_ref(project), cwd=wd) == base
    assert git("for-each-ref", history_ref_of(project.id), cwd=wd) == ""


def test_without_an_app_commit_the_seen_head_is_the_tip(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    base = git("rev-parse", "HEAD", cwd=wd)
    _see(project)
    (wd / "config.yaml").write_text("scenario: mine\n")
    mine = user_commit(wd)

    assert history.tip(project) == base
    _see(project)

    tip = str(history.tip(project))
    assert parents_of(wd, tip) == [base, mine]
    assert git("log", "-1", "--format=%an|%s|%(trailers)", tip, cwd=wd) == (
        "Ada|Outside change|"
    )
    assert _changed(wd, tip) == ["M\tconfig.yaml"]
    assert history.pending_paths(project) == set()


def test_an_outside_commit_takes_deletions_renames_and_modes(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    _see(project)
    git("mv", "notes.md", "renamed.md", cwd=wd)
    git("rm", "-q", "config.yaml", cwd=wd)
    (wd / "Snakefile").chmod(0o755)
    (wd / "results").mkdir()
    (wd / "results" / "kept.csv").write_text("1\n")
    git("add", "-f", "results/kept.csv", cwd=wd)
    user_commit(wd)
    before = checkout_state(wd)

    _see(project)

    tip = str(history.tip(project))
    assert _changed(wd, tip) == [
        "M\tSnakefile",
        "D\tconfig.yaml",
        "D\tnotes.md",
        "A\trenamed.md",
        "A\tresults/kept.csv",
    ]
    assert git("ls-tree", tip, "Snakefile", cwd=wd).startswith("100755")
    assert history.pending_paths(project) == set()
    assert checkout_state(wd) == before


def test_an_outside_commit_leaves_edits_and_kept_paths_pending(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    _see(project)
    (wd / "config.yaml").write_text("committed\n")
    (wd / "notes.md").write_text("by the app\n")
    user_commit(wd)
    (wd / "Snakefile").write_text("uncommitted\n")

    head = history.outside_head(project)
    assert head is not None
    history.commit_outside(project, head, keep={"notes.md"}, author=ADA)

    assert _changed(wd, str(history.tip(project))) == ["M\tconfig.yaml"]
    assert history.pending_paths(project) == {"Snakefile", "notes.md"}


def test_an_outside_commit_takes_what_a_sparse_checkout_left_out(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    (wd / "b").mkdir()
    (wd / "b" / "x.txt").write_text("old")
    git("add", "b", cwd=wd)
    git("commit", "-m", "old", cwd=wd)
    old = git("rev-parse", "HEAD", cwd=wd)
    (wd / "b" / "x.txt").write_text("new")
    git("commit", "-am", "new", cwd=wd)
    new = git("rev-parse", "HEAD", cwd=wd)
    git("checkout", "-q", old, cwd=wd)
    git("sparse-checkout", "set", "a", cwd=wd)
    _see(project)
    git("checkout", "-q", new, cwd=wd)
    assert not (wd / "b").exists()

    _see(project)

    assert _changed(wd, str(history.tip(project))) == ["M\tb/x.txt"]
    assert history.pending_paths(project) == set()


def test_an_outside_commit_takes_submodule_pins(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    (wd / "mod").mkdir()
    for pin in ("a" * 40, "b" * 40):
        git("update-index", "--add", "--cacheinfo", f"160000,{pin},mod", cwd=wd)
        git("commit", "-m", "pin", cwd=wd)
        _see(project)

    tip = str(history.tip(project))
    assert _changed(wd, tip) == ["M\tmod"]
    assert git("rev-parse", f"{tip}:mod", cwd=wd) == "b" * 40
    assert history.pending_paths(project) == set()


def test_a_head_move_without_file_changes_still_gets_a_commit(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    base = git("rev-parse", "HEAD", cwd=wd)
    _see(project)
    git("commit", "--allow-empty", "-m", "empty", cwd=wd)
    mine = git("rev-parse", "HEAD", cwd=wd)

    _see(project)

    assert parents_of(wd, str(history.tip(project))) == [base, mine]


def test_a_linked_worktree_has_its_own_outside_changes(
    registered: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = registered
    linked = add_worktree(wd, tmp_path / "linked")
    other = Project(id=uuid.UUID(int=8), name="Linked", path=str(linked))
    _see(project)
    _see(other)
    (linked / "config.yaml").write_text("linked\n")
    mine = user_commit(linked)

    assert history.outside_head(project) is None
    _see(other)

    assert parents_of(wd, str(history.tip(other)))[1] == mine
    assert history.tip(project) == git("rev-parse", "HEAD", cwd=wd)


def test_an_app_owned_project_has_no_outside_head(
    owned: tuple[Project, Path],
) -> None:
    project, _wd = owned

    assert history.outside_head(project) is None


def test_a_ref_that_keeps_failing_refuses_the_outside_commit(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    _see(project)
    git("commit", "--allow-empty", "-m", "empty", cwd=wd)
    block_app_ref(wd, project.id)
    head = history.outside_head(project)
    assert head is not None

    with pytest.raises(UnprocessableError) as refused:
        history.commit_outside(project, head, keep=set(), author=ADA)

    assert str(wd) not in str(refused.value.detail)


def test_turn_diff_skips_commits_in_between(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)
    turn, other = uuid.UUID(int=1), uuid.UUID(int=2)
    (wd / "notes.md").write_text("ONE\ntwo\nthree\nfour\n")
    first = _commit(project, None, "before the run", ("Turn", str(turn)))
    (wd / "config.yaml").write_text("uploaded\n")
    _commit(project, None, "upload")
    (wd / "notes.md").write_text("ONE\nTWO\nthree\nfour\n")
    (wd / "new.txt").write_text("new\n")
    last = _commit(project, None, "end of turn", ("Turn", str(turn)))
    (wd / "Snakefile").write_text("later\n")
    _commit(project, None, "later", ("Turn", str(other)))

    assert history.turn_commits(project, [turn]) == [first, last]
    diff = history.turn_diff(project, [turn])

    assert diff is not None
    assert (diff.parent, diff.commit) == (pin, last)
    assert [(f.path, f.status) for f in diff.files] == [
        ("new.txt", "added"),
        ("notes.md", "modified"),
    ]
    assert git("cat-file", "blob", f"{diff.from_tree}:notes.md", cwd=wd) == (
        "one\ntwo\nthree\nfour"
    )
    assert git("cat-file", "blob", f"{diff.to_tree}:notes.md", cwd=wd) == (
        "ONE\nTWO\nthree\nfour"
    )


def test_turn_diff_skips_undone_turns(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    kept, undone = uuid.UUID(int=1), uuid.UUID(int=2)
    (wd / "notes.md").write_text("kept\n")
    first = _commit(project, None, "kept", ("Turn", str(kept)))
    (wd / "config.yaml").write_text("undone\n")
    _commit(project, None, "undone", ("Turn", str(undone)))
    (wd / "config.yaml").write_text("scenario: base\n")
    _commit(project, None, "revert", ("Undoes", str(undone)))

    assert history.turn_commits(project, [kept, undone]) == [first]
    assert history.turn_commits(project, [undone]) == []
    assert history.turn_diff(project, [undone]) is None


def test_a_user_name_cannot_forge_a_header_or_trailer(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    forger = history.Identity(
        "Eve <boss@corp>\ncommitter Mallory", "eve@x\n>\n\nUndoes: 1"
    )
    turn = uuid.UUID(int=1)
    (wd / "config.yaml").write_text("x\n")

    sha = history.commit_paths(
        project,
        None,
        author=forger,
        subject="a subject\nTurn: " + str(turn) + " " + "y" * 90,
        trailers=[("Requested-by", f"{forger.name}\nTurn: {turn}")],
    )

    raw = git("cat-file", "commit", str(sha), cwd=wd).splitlines()
    assert [line.split(" ")[0] for line in raw[:4]] == [
        "tree",
        "parent",
        "author",
        "committer",
    ]
    assert raw[2].startswith("author Eve boss@corpcommitter Mallory <eve@xUndoes: 1> ")
    assert raw[3].startswith("committer pypsa-app <pypsa-app@localhost> ")
    assert len(raw[5]) == 72
    assert len(raw) == 8
    assert raw[7].startswith("Requested-by: ")
    assert history.turn_commits(project, [turn]) == []


def test_the_apps_committer_wins_over_the_repos_config(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    git("config", "committer.name", "someone else", cwd=wd)
    (wd / "config.yaml").write_text("x\n")

    sha = _commit(project)

    assert git("log", "-1", "--format=%cn", str(sha), cwd=wd) == "pypsa-app"


def test_restore_reads_an_ignored_file_the_users_head_no_longer_tracks(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    turn = uuid.UUID(int=1)
    (wd / "results").mkdir()
    (wd / "results" / "kept.csv").write_text("1\n")
    git("add", "-f", "results/kept.csv", cwd=wd)
    git("commit", "-m", "track a result", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    git("rm", "--cached", "results/kept.csv", cwd=wd)
    git("commit", "-m", "stop tracking it", cwd=wd)
    (wd / "results" / "kept.csv").write_text("2\n")
    _commit(project, None, "turn", ("Turn", str(turn)))
    diff = history.turn_diff(project, [turn])
    assert diff is not None

    restored = restore_paths(project, diff.from_tree, diff.to_tree)

    assert restored == (1, [])
    assert (wd / "results" / "kept.csv").read_text() == "1\n"


@pytest.mark.parametrize("linked", [False, True], ids=["file", "store-link"])
def test_restore_keeps_a_deleted_ignored_file_that_someone_wrote_again(
    registered: tuple[Project, Path], tmp_path: Path, *, linked: bool
) -> None:
    project, wd = registered
    turn = uuid.UUID(int=1)
    (wd / "results").mkdir()
    (wd / "results" / "kept.csv").write_text("1\n")
    git("add", "-f", "results/kept.csv", cwd=wd)
    git("commit", "-m", "track a result", cwd=wd)
    (wd / "results" / "kept.csv").unlink()
    _commit(project, None, "turn", ("Turn", str(turn)))
    diff = history.turn_diff(project, [turn])
    assert diff is not None
    if linked:
        stored = tmp_path / "store" / "blob"
        stored.parent.mkdir(exist_ok=True)
        stored.write_text("someone else\n")
        (wd / "results" / "kept.csv").symlink_to(stored)
    else:
        (wd / "results" / "kept.csv").write_text("someone else\n")

    restored = restore_paths(project, diff.from_tree, diff.to_tree)

    assert restored == (0, ["results/kept.csv"])
    assert (wd / "results" / "kept.csv").read_text() == "someone else\n"


def test_many_new_files_take_a_fixed_number_of_git_calls(
    owned: tuple[Project, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    project, wd = owned
    calls = []
    real = subprocess.Popen

    def counted(argv, **kwargs):
        calls.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counted)
    history.pending_paths(project)
    clean = len(calls)
    calls.clear()
    (wd / "data").mkdir()
    for n in range(20):
        (wd / "data" / f"{n}.csv").write_text(f"{n}\n")

    assert len(history.pending_paths(project)) == 20
    # One stores the blobs, one puts them in the index.
    assert len(calls) == clean + 2


def test_a_sparse_checkout_leaves_nothing_pending(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    for name in ("a", "b"):
        (wd / name).mkdir()
        (wd / name / "x.txt").write_text(name)
    git("add", ".", cwd=wd)
    git("commit", "-m", "folders", cwd=wd)
    git("sparse-checkout", "set", "a", cwd=wd)
    assert not (wd / "b").exists()

    assert history.pending_paths(project) == set()
    (wd / "a" / "x.txt").unlink()
    assert history.pending_paths(project) == {"a/x.txt"}


def test_a_commit_keeps_the_files_outside_a_sparse_checkout(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    (wd / "b").mkdir()
    (wd / "b" / "x.txt").write_text("b")
    git("add", "b", cwd=wd)
    git("commit", "-m", "folder", cwd=wd)
    git("sparse-checkout", "set", "a", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")

    sha = _commit(project)

    assert git("show", f"{sha}:b/x.txt", cwd=wd) == "b"
    assert not (wd / "b").exists()
    assert history.pending_paths(project) == set()


def test_a_commit_in_a_partial_clone_fetches_nothing(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    (wd / "b").mkdir()
    (wd / "b" / "x.txt").write_text("b")
    git("add", "b", cwd=wd)
    git("commit", "-m", "folder", cwd=wd)
    git("sparse-checkout", "set", "a", cwd=wd)
    blob = git("rev-parse", "HEAD:b/x.txt", cwd=wd)
    (wd / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    git("config", "core.repositoryformatversion", "1", cwd=wd)
    git("config", "extensions.partialClone", "origin", cwd=wd)
    git("config", "remote.origin.promisor", "true", cwd=wd)
    git("config", "remote.origin.url", "ssh://host.invalid/repo", cwd=wd)
    git("config", "core.sshCommand", f"touch '{tmp_path / 'ran'}'; false", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")

    assert _commit(project) is not None

    assert not (tmp_path / "ran").exists()


def test_leaving_the_branch_keeps_its_commits(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")
    abandoned = _commit(project)
    git("checkout", "main", cwd=wd)
    (wd / "config.yaml").write_text("scenario: low\n")

    second = _commit(project)
    (wd / "config.yaml").write_text("scenario: mid\n")
    third = _commit(project)

    branch = "pypsa-app/my-study-2030"
    assert git("rev-parse", branch, cwd=wd) == abandoned
    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == f"{branch}-2"
    assert git("rev-parse", f"{second}^", cwd=wd) == pin
    assert git("rev-parse", f"{third}^", cwd=wd) == second


def test_a_branch_head_contains_is_taken_again(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    (wd / "config.yaml").write_text("scenario: high\n")
    first = _commit(project)
    git("checkout", "main", cwd=wd)
    git("merge", "--ff-only", "pypsa-app/my-study-2030", cwd=wd)
    (wd / "config.yaml").write_text("scenario: low\n")

    second = _commit(project)

    head = git("symbolic-ref", "--short", "HEAD", cwd=wd)
    assert head == "pypsa-app/my-study-2030"
    assert git("rev-parse", f"{second}^", cwd=wd) == first


def test_a_dropped_year_is_no_branch_number(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    project.name = "study 2030"
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    project.name = "study"
    (wd / "config.yaml").write_text("scenario: low\n")

    _commit(project)

    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == "pypsa-app/study"


def test_adopting_a_copy_keeps_a_branch_the_history_left(
    owned: tuple[Project, Path],
) -> None:
    project, wd = owned
    git("checkout", "-b", "pypsa-app/my-study-2030", cwd=wd)
    git("commit", "--allow-empty", "-m", "on the branch", cwd=wd)
    kept = git("rev-parse", "HEAD", cwd=wd)
    other = git("commit-tree", "main^{tree}", "-p", "main", "-m", "app", cwd=wd)
    source = Project(id=uuid.UUID(int=9), path=str(wd))
    git("update-ref", history_ref_of(source.id), other, cwd=wd)

    history.adopt_copy(project, source)

    assert git("rev-parse", "pypsa-app/my-study-2030", cwd=wd) == kept
    head = git("symbolic-ref", "--short", "HEAD", cwd=wd)
    assert head == "pypsa-app/my-study-2030-2"
    assert git("rev-parse", "HEAD", cwd=wd) == other


def test_a_users_pypsa_app_branch_is_left_alone(owned: tuple[Project, Path]) -> None:
    project, wd = owned
    git("branch", "pypsa-app", cwd=wd)
    pin = git("rev-parse", "HEAD", cwd=wd)
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    project.name = "renamed"
    (wd / "config.yaml").write_text("scenario: low\n")

    _commit(project)

    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == "pypsa-app-renamed"
    branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=wd)
    assert branches.splitlines() == ["main", "pypsa-app", "pypsa-app-renamed"]
    assert git("rev-parse", "pypsa-app", cwd=wd) == pin


def test_turn_commits_ignore_the_repos_grep_settings(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    git("config", "grep.patternType", "fixed", cwd=wd)
    turn = uuid.UUID(int=1)
    (wd / "config.yaml").write_text("scenario: high\n")
    sha = _commit(project, None, "change", ("Turn", str(turn)))

    assert history.turn_commits(project, [turn]) == [sha]


BRANCH = "pypsa-app/my-study-2030"


def _write_bundle(project: Project, pin: str | None, tmp_path: Path) -> Path:
    path = tmp_path / "out.bundle"
    with path.open("wb") as out:
        assert history.write_bundle(project, pin, out)
    return path


def _prerequisites(bundle: Path) -> list[str]:
    header = bundle.read_bytes().partition(b"\n\n")[0].decode().splitlines()
    assert header[0] == "# v2 git bundle"
    assert [line.split(" ")[1] for line in header if line[0] not in "#-"] == [
        f"refs/heads/{BRANCH}"
    ]
    return [line[1:] for line in header if line.startswith("-")]


def _fetched(bundle: Path, tmp_path: Path, *, upstream: bool = True) -> list[str]:
    """The branch's commits, newest first, fetched into a clone or an empty repo."""
    target = tmp_path / "target"
    if upstream:
        git("clone", str(tmp_path / "origin"), str(target), cwd=tmp_path)
    else:
        git("init", str(target), cwd=tmp_path)
    git("fetch", str(bundle), f"{BRANCH}:{BRANCH}", cwd=target)
    git("fsck", "--strict", cwd=target)
    return git("log", "--format=%H", BRANCH, cwd=target).split()


def _two_commits(project: Project, wd: Path) -> list[str | None]:
    """Commit twice, return the commits newest first."""
    (wd / "config.yaml").write_text("scenario: high\n")
    first = _commit(project)
    (wd / "config.yaml").write_text("scenario: low\n")
    return [_commit(project), first]


def _two_upstream_commits(tmp_path: Path) -> str:
    """Put a second commit on the origin, return it."""
    origin = tmp_path / "origin"
    (origin / "notes.md").write_text("upstream\n")
    git("commit", "-am", "second", cwd=origin)
    return git("rev-parse", "HEAD", cwd=origin)


def _make_shallow(wd: Path, tmp_path: Path) -> str:
    """Replace the checkout with a depth-1 one of a two-commit origin."""
    pin = _two_upstream_commits(tmp_path)
    shutil.rmtree(wd)
    origin = f"file://{tmp_path / 'origin'}"
    git("clone", "--depth", "1", origin, str(wd), cwd=tmp_path)
    return pin


def test_a_bundle_puts_the_commits_on_the_pin(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)
    commits = _two_commits(project, wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert _prerequisites(bundle) == [pin]
    assert _fetched(bundle, tmp_path) == [*commits, pin]


@pytest.mark.parametrize("pinned", [True, False], ids=["pin", "no-pin"])
def test_a_shallow_checkout_needs_its_boundary_commit(
    owned: tuple[Project, Path], tmp_path: Path, *, pinned: bool
) -> None:
    project, wd = owned
    pin = _make_shallow(wd, tmp_path)
    commits = _two_commits(project, wd)

    bundle = _write_bundle(project, pin if pinned else None, tmp_path)

    assert _prerequisites(bundle) == [pin]
    assert _fetched(bundle, tmp_path)[:3] == [*commits, pin]


def test_a_shallow_boundary_beside_the_pin_is_a_prerequisite_too(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    pin = _make_shallow(wd, tmp_path)
    origin = tmp_path / "origin"
    git("checkout", "-b", "side", "HEAD^", cwd=origin)
    (origin / "side-1.txt").write_text("1\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "side 1", cwd=origin)
    (origin / "side-2.txt").write_text("2\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "side 2", cwd=origin)
    side = git("rev-parse", "HEAD", cwd=origin)
    git("checkout", "main", cwd=origin)
    git("fetch", "--depth", "1", "origin", "side", cwd=wd)
    git(
        "merge",
        "--allow-unrelated-histories",
        "-Xours",
        "-m",
        "x",
        "FETCH_HEAD",
        cwd=wd,
    )
    merge = git("rev-parse", "HEAD", cwd=wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert sorted(_prerequisites(bundle)) == sorted([pin, side])
    assert _fetched(bundle, tmp_path)[0] == merge


def test_a_history_without_changes_still_has_the_branch(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert _fetched(bundle, tmp_path) == [pin]


def test_a_registered_folder_bundles_the_app_ref_and_stays_as_it_is(
    registered: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = registered
    pin = git("rev-parse", "HEAD", cwd=wd)
    commits = _two_commits(project, wd)
    before = checkout_state(wd), git("for-each-ref", cwd=wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert _fetched(bundle, tmp_path) == [*commits, pin]
    assert (checkout_state(wd), git("for-each-ref", cwd=wd)) == before


@pytest.mark.parametrize("pin", [None, "b" * 40], ids=["none", "unknown"])
def test_without_a_pin_the_bundle_is_complete(
    owned: tuple[Project, Path], tmp_path: Path, pin: str | None
) -> None:
    project, wd = owned
    base = git("rev-parse", "HEAD", cwd=wd)
    commits = _two_commits(project, wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert _prerequisites(bundle) == []
    assert _fetched(bundle, tmp_path, upstream=False) == [*commits, base]


def test_a_sha256_repository_gives_a_bundle_git_can_fetch(
    registered: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = registered
    shutil.rmtree(wd / ".git")
    git("init", "--object-format=sha256", cwd=wd)
    git("add", ".", cwd=wd)
    git("commit", "-m", "init", cwd=wd)
    pin = git("rev-parse", "HEAD", cwd=wd)
    target = tmp_path / "target"
    git("clone", "--no-local", str(wd), str(target), cwd=tmp_path)
    commits = _two_commits(project, wd)

    bundle = _write_bundle(project, pin, tmp_path)

    git("fetch", str(bundle), f"{BRANCH}:{BRANCH}", cwd=target)
    assert git("log", "--format=%H", BRANCH, cwd=target).split() == [*commits, pin]


def test_a_pin_outside_the_history_gives_a_complete_bundle(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    commits = _two_commits(project, wd)
    pin = _two_upstream_commits(tmp_path)
    git("fetch", "origin", cwd=wd)

    bundle = _write_bundle(project, pin, tmp_path)

    assert _prerequisites(bundle) == []
    assert _fetched(bundle, tmp_path, upstream=False)[:2] == commits


def test_a_numbered_branch_is_bundled_under_the_plain_name(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    pin = git("rev-parse", "HEAD", cwd=wd)
    _two_commits(project, wd)
    git("checkout", "main", cwd=wd)
    (wd / "config.yaml").write_text("scenario: mid\n")
    commit = _commit(project)
    assert git("symbolic-ref", "--short", "HEAD", cwd=wd) == f"{BRANCH}-2"

    bundle = _write_bundle(project, pin, tmp_path)

    assert history.branch_name(project) == BRANCH
    assert _fetched(bundle, tmp_path) == [commit, pin]


def test_a_repository_without_a_commit_has_no_bundle(
    owned: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = owned
    shutil.rmtree(wd)
    git("init", str(wd), cwd=tmp_path)

    with (tmp_path / "out.bundle").open("wb") as out:
        assert history.write_bundle(project, None, out) is False


def test_a_pack_that_lacks_objects_is_refused_without_gits_words(
    owned: tuple[Project, Path], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    project, wd = owned
    (wd / "config.yaml").write_text("scenario: high\n")
    _commit(project)
    blob = git("rev-parse", "HEAD:config.yaml", cwd=wd)
    (wd / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    with (
        (tmp_path / "out.bundle").open("wb") as out,
        pytest.raises(UnprocessableError) as refused,
    ):
        history.write_bundle(project, None, out)

    assert refused.value.detail == "The project's history could not be packed"
    assert blob in caplog.text


def test_two_worktrees_of_one_repository_keep_separate_histories(
    registered: tuple[Project, Path], tmp_path: Path
) -> None:
    project, wd = registered
    project.path = str(wd)
    other_wd = add_worktree(wd, tmp_path / "other")
    other = Project(id=uuid.UUID(int=8), name="other", path=str(other_wd))
    assert history.seen_head_ref(Project(id=uuid.UUID(int=1))) is None

    (wd / "config.yaml").write_text("scenario: high\n")
    first = _commit(project)
    (other_wd / "config.yaml").write_text("scenario: low\n")
    second = _commit(other)

    assert history.tip(project) == first
    assert history.tip(other) == second
    assert git("rev-parse", f"{second}^", cwd=wd) != first

    history.drop_refs(other)

    assert git("for-each-ref", "--format=%(refname)", "refs/pypsa-app/", cwd=wd) == (
        history_ref_of(project.id)
    )


def test_the_log_leaves_out_what_is_behind_a_merge(
    registered: tuple[Project, Path],
) -> None:
    project, wd = registered
    turn = uuid.uuid4()
    base = git("rev-parse", "HEAD", cwd=wd)
    tree = git("rev-parse", "HEAD^{tree}", cwd=wd)
    theirs = git(
        "commit-tree", tree, "-p", base, "-m", f"theirs\n\nTurn: {turn}", cwd=wd
    )

    merge = workdir_git.commit_tree(
        project,
        tree,
        [base, theirs],
        f"merge\n\nTurn: {turn}\n",
        ("Ada", "ada@example.org"),
    )
    git("update-ref", history_ref_of(project.id), merge, cwd=wd)

    assert git("log", "-1", "--format=%P", merge, cwd=wd) == f"{base} {theirs}"
    assert history.turn_commits(project, [turn]) == [merge]


def test_refs_move_together_or_not_at_all(registered: tuple[Project, Path]) -> None:
    project, wd = registered
    head = git("rev-parse", "HEAD", cwd=wd)
    other = git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "x", cwd=wd)
    first, second = "refs/pypsa-app/a", "refs/pypsa-app/b"

    with pytest.raises(UnprocessableError):
        workdir_git.update_refs(project, [(first, head, ""), (second, head, other)])
    assert git("for-each-ref", "refs/pypsa-app/", cwd=wd) == ""

    workdir_git.update_refs(project, [(first, head, ""), (second, head, "")])
    workdir_git.update_refs(project, [(first, other, head), (second, other, head)])

    assert git("rev-parse", first, second, cwd=wd).split() == [other, other]
