"""Read-only git access to a project's workflow checkout.

The one module in pypsa-app that shells out to git. The project workdir is the
checkout, so every command here runs in `project_dir(project)`. It reads that
tree to build the diff story: what a run changed, how the effective config
deviates from the pinned commit, per-turn snapshots.

Read-only means it never mutates the working tree, the real index, or HEAD of a
repo it was handed. The only writes are object-db writes (a throwaway-index
tree) and gc-keeping refs under refs/pypsa-app/. The one exception is `restore_paths`,
which rewrites the working-tree files one turn changed (never the real index or HEAD).
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.process.command import run_git
from pypsa_app.backend.workdir.paths import has_workflow, project_dir
from pypsa_app.backend.workdir.tree import top_level_symlinks
from runner.plugin.pypsa_app_snapshot import GitError, head_commit

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.process.command import CommandResult


_Status = Literal["added", "modified", "deleted", "renamed"]

_STATUS_MAP: dict[str, _Status] = {"A": "added", "M": "modified", "D": "deleted"}


class ChangedFile(NamedTuple):
    """One entry in a tree-to-tree diff.

    additions/deletions are None for binary files. old_path is set only for
    renames and holds the pre-rename path.
    """

    path: str
    status: _Status
    additions: int | None
    deletions: int | None
    old_path: str | None


def current_branch(project: Project) -> str | None:
    """Return the checkout's current branch name, or None when detached or absent.

    `--abbrev-ref HEAD` reads back the literal `HEAD` on a detached checkout,
    which is not a branch name, so that value maps to None too.
    """
    if not has_workflow(project):
        return None
    branch = _git(project, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return branch if branch and branch != "HEAD" else None


def commit_tree_of(project: Project, committish: str) -> str:
    """Tree SHA of a commit or tree, so callers pass either interchangeably."""
    return _git(project, "rev-parse", f"{committish}^{{tree}}").stdout.strip()


def snapshot_tree(project: Project) -> str:
    """Tree SHA of the current working tree, built through a throwaway index.

    The repo's .gitignore and .git/info/exclude are honoured, so
    results/resources/.snakemake and the app's own .pypsa-app/ never enter the
    tree. Top-level symlinks (the shared-dir links) are dropped. Untracked
    non-ignored files become tree entries and later show up as added-file
    patches.

    The index starts from HEAD rather than empty: `add -A` into an empty index
    skips every path an ignore rule matches, and a workflow may track dozens
    of files under ignored directories (data/*.csv, benchmarks/.gitkeep), which
    would then diff as deleted on every turn. Seeded from HEAD, the ignore
    rules apply only to untracked files, as they do in a real checkout.

    git never looks inside a nested repository, whose config can name commands
    to run, so the only gitlinks in the tree are HEAD's own submodule pins.
    """
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}
        _git(project, "read-tree", "HEAD", env=env)
        pins = _drop_gitlinks(project, env)
        _drop_replaced_files(project, env)
        nested = _nested_repositories(project, env)
        skip = [f":(exclude,literal){path}" for path in nested]
        _git(project, "add", "-A", "--", *skip, env=env)
        # A repository created since the listing is not in `nested`.
        _drop_gitlinks(project, env)
        drop = top_level_symlinks(project)
        if drop:
            _git(
                project,
                "rm",
                "--cached",
                "--ignore-unmatch",
                "-q",
                "--",
                *drop,
                env=env,
            )
        _restore_gitlinks(project, pins, env)
        return _git(project, "write-tree", env=env).stdout.strip()
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)


def _drop_gitlinks(project: Project, env: dict[str, str]) -> dict[str, str]:
    """Remove every gitlink from the index, return them as {path: sha}."""
    gitlinks = _gitlinks(project, env)
    if gitlinks:
        literal = {**env, "GIT_LITERAL_PATHSPECS": "1"}
        _git(project, "update-index", "--force-remove", "--", *gitlinks, env=literal)
        # `--force-remove` exits 0 for a path it does not find.
        if _gitlinks(project, env):
            msg = "A submodule could not be left out of the snapshot."
            raise UnprocessableError(msg)
    return gitlinks


def _gitlinks(project: Project, env: dict[str, str]) -> dict[str, str]:
    """Return every gitlink in the index as {path: sha}."""
    listed = _git(project, "ls-files", "-s", "-z", env=env, exact=True).stdout
    gitlinks = {}
    for line in listed.split("\0"):
        if line.startswith("160000 "):
            meta, path = line.split("\t", 1)
            gitlinks[path] = meta.split()[1]
    return gitlinks


def _drop_replaced_files(project: Project, env: dict[str, str]) -> None:
    """Remove each file from the index that is a folder on disk.

    git lists a nested repository only when no index entry has its path.
    """
    root = project_dir(project)
    listed = _git(project, "ls-files", "-z", env=env, exact=True).stdout
    replaced = [
        path
        for path in listed.split("\0")
        if path and (root / path).is_dir() and not (root / path).is_symlink()
    ]
    if replaced:
        literal = {**env, "GIT_LITERAL_PATHSPECS": "1"}
        _git(project, "update-index", "--force-remove", "--", *replaced, env=literal)


def _nested_repositories(project: Project, env: dict[str, str]) -> list[str]:
    """Return the nested repositories outside the index, which git lists as `path/`."""
    listed = _git(
        project,
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
        env=env,
        exact=True,
    ).stdout
    return [path[:-1] for path in listed.split("\0") if path.endswith("/")]


def _restore_gitlinks(
    project: Project, gitlinks: dict[str, str], env: dict[str, str]
) -> None:
    """Put gitlinks back, except where the folder is gone, a symlink or plain files."""
    if not gitlinks:
        return
    listed = _git(project, "ls-files", "-z", env=env, exact=True).stdout
    files = set(listed.split("\0"))
    folders = {str(parent) for f in files for parent in PurePosixPath(f).parents}
    root = project_dir(project).resolve()
    entries = []
    for path, sha in gitlinks.items():
        parents = {str(parent) for parent in PurePosixPath(path).parents}
        folder = root / path
        present = folder.is_dir() and folder.resolve() == folder
        if present and path not in files | folders and not parents & files:
            entries += ["--cacheinfo", f"160000,{sha},{path}"]
    if entries:
        literal = {**env, "GIT_LITERAL_PATHSPECS": "1"}
        _git(project, "update-index", "--add", *entries, env=literal)


def diff_summary(project: Project, from_tree: str, to_tree: str) -> list[ChangedFile]:
    """Return changed files between two trees, rename-detected, sorted by path."""
    name_status = _git(
        project, "diff", "-M", "--name-status", "-z", from_tree, to_tree
    ).stdout
    numstat = _git(project, "diff", "-M", "--numstat", "-z", from_tree, to_tree).stdout
    counts = _parse_numstat(numstat)
    changes = []
    for status, old_path, path in _parse_name_status(name_status):
        additions, deletions = counts.get(path, (0, 0))
        changes.append(ChangedFile(path, status, additions, deletions, old_path))
    return sorted(changes, key=lambda change: change.path)


def graft_paths(project: Project, base: str, source: str, paths: list[str]) -> str:
    """Return ``base`` with ``paths`` taken from ``source``, absent where source is."""
    if not paths:
        return base
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {
            "GIT_INDEX_FILE": str(Path(index_dir) / "index"),
            "GIT_LITERAL_PATHSPECS": "1",
        }
        _git(project, "read-tree", base, env=env)
        _git(project, "update-index", "--force-remove", "--", *paths, env=env)
        listed = _git(
            project, "ls-tree", "-r", "-z", source, "--", *paths, env=env
        ).stdout
        entries = []
        for line in listed.split("\0"):
            if not line:
                continue
            meta, path = line.split("\t", 1)
            mode, _kind, sha = meta.split()
            entries += ["--cacheinfo", f"{mode},{sha},{path}"]
        if entries:
            _git(project, "update-index", "--add", *entries, env=env)
        return _git(project, "write-tree", env=env).stdout.strip()
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)


class Restored(NamedTuple):
    """What `restore_paths` did: how many paths it put back, and the ones it kept."""

    restored: int
    kept: list[str]


def restore_paths(project: Project, from_tree: str, to_tree: str) -> Restored:
    """Put the paths that differ between two trees back to their ``from_tree`` state.

    Only the ``from_tree``-to-``to_tree`` diff is touched, both sides of a rename,
    so edits to any other path stay. A path whose working tree no longer matches
    ``to_tree`` was changed since, and is kept with the other side of its rename.
    A throwaway index seeded from ``from_tree`` checks the files out, and a path
    absent from ``from_tree`` is unlinked unless a parent no longer resolves
    inside the workdir.
    """
    groups: list[set[str]] = []
    for change in diff_summary(project, from_tree, to_tree):
        group = {change.path}
        if change.old_path is not None:
            group.add(change.old_path)
        groups.append(group)
    if not groups:
        return Restored(0, [])
    since = _changed_since(project, to_tree, sorted(set().union(*groups)))
    kept = {p for group in groups if group & since for p in group}
    paths = {p for group in groups for p in group} - kept
    if not paths:
        return Restored(0, sorted(kept))
    root = project_dir(project)
    ordered = sorted(paths)
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        # Changed paths are file names, never globs: `data[1].csv` must not
        # also select `data1.csv`.
        env = {
            "GIT_INDEX_FILE": str(Path(index_dir) / "index"),
            "GIT_LITERAL_PATHSPECS": "1",
        }
        _git(project, "read-tree", from_tree, env=env)
        present = {
            p
            for p in _git(
                project, "ls-files", "-z", "--", *ordered, env=env
            ).stdout.split("\0")
            if p
        }
        if present:
            _git(project, "checkout-index", "-f", "--", *sorted(present), env=env)
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)
    real_root = root.resolve()
    for path in ordered:
        if path in present:
            continue
        target = root / path
        # The trees are from the turn, the working tree is from now: a parent
        # that became a symlink would unlink outside the workdir.
        if not target.parent.resolve().is_relative_to(real_root):
            continue
        # A turn that swapped a file and a directory left a directory here, or a
        # file where this path's parent should be: the checkout already restored it.
        if target.is_symlink() or target.is_file():
            target.unlink()
    return Restored(len(paths), sorted(kept))


def _changed_since(project: Project, tree: str, paths: list[str]) -> set[str]:
    """Return the paths whose working tree no longer matches ``tree``."""
    now = snapshot_tree(project)
    out = _git(
        project,
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        tree,
        now,
        "--",
        *paths,
        env={"GIT_LITERAL_PATHSPECS": "1"},
    ).stdout
    return {p for p in out.split("\0") if p}


def show_file(project: Project, committish: str, path: str) -> str | None:
    """File content at a commit or tree, or None when the path is absent."""
    result = _git(project, "show", f"{committish}:{path}", check=False)
    if result.returncode != 0:
        return None
    return result.stdout


def anchor_ref(project: Project, name: str, obj_sha: str) -> None:
    """Point refs/pypsa-app/{name} at an object to keep it gc-alive.

    The ref lives inside the checkout's .git, so dropping a provisioned workdir
    (rmtree) cleans it up. A registered repo keeps its refs, which is what a
    user-owned checkout wants anyway.
    """
    _git(project, "update-ref", f"refs/pypsa-app/{name}", obj_sha)


def turn_base_ref(message_id: uuid.UUID) -> str:
    """Return the anchor name of the tree a turn's changes are diffed from."""
    return f"turn-bases/{message_id}"


def anchored(project: Project, name: str) -> str | None:
    """Return the object refs/pypsa-app/{name} points at, or None without that ref."""
    result = _git(
        project,
        "rev-parse",
        "--verify",
        "--quiet",
        f"refs/pypsa-app/{name}",
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def head_sha_at(path: Path) -> str | None:
    """HEAD commit SHA of a repo at a path, or None when it is not readable.

    Path-based because registration inspects a directory before any Project row
    exists to resolve it from. Naming the git dir never finds a parent repository,
    and also reads a repo another uid owns, such as an operator-mounted tree.
    """
    result = run_git(["--git-dir=.git", "rev-parse", "HEAD"], cwd=path, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def checkout_commit(path: Path) -> str | None:
    """HEAD commit SHA of the checkout at a path, None without a repository or commit.

    A parent repository never counts. Raises `UnprocessableError` for a `.git` that
    is there but cannot be read.
    """
    try:
        return head_commit(path)
    except GitError as exc:
        msg = "The project's git state could not be read"
        raise UnprocessableError(msg) from exc


def origin_url(path: Path) -> str | None:
    """Fetch URL of `origin` in a repo at a path, or None when there is none."""
    result = run_git(["remote", "get-url", "origin"], cwd=path, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _git(
    project: Project,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
    exact: bool = False,
) -> CommandResult:
    """Run a git command in the project's checkout, raising on failure."""
    return run_git(args, cwd=project_dir(project), env=env, check=check, exact=exact)


def _parse_name_status(
    data: str,
) -> list[tuple[_Status, str | None, str]]:
    """Parse `diff --name-status -z` into (status, old_path, path) records."""
    tokens = data.split("\0")
    records: list[tuple[_Status, str | None, str]] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "":
            i += 1
            continue
        if token[0] == "R":
            records.append(("renamed", tokens[i + 1], tokens[i + 2]))
            i += 3
        else:
            status = _STATUS_MAP.get(token[0], "modified")
            records.append((status, None, tokens[i + 1]))
            i += 2
    return records


def _parse_numstat(data: str) -> dict[str, tuple[int | None, int | None]]:
    """Parse `diff --numstat -z` into {path: (additions, deletions)}.

    A `-` count means a binary file and maps to None. Rename records carry the
    counts token followed by two NUL-separated paths; the new path is keyed.
    """
    tokens = data.split("\0")
    counts: dict[str, tuple[int | None, int | None]] = {}
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "":
            i += 1
            continue
        adds_s, dels_s, path_part = token.split("\t")
        if path_part == "":
            path = tokens[i + 2]
            i += 3
        else:
            path = path_part
            i += 1
        adds = None if adds_s == "-" else int(adds_s)
        dels = None if dels_s == "-" else int(dels_s)
        counts[path] = (adds, dels)
    return counts
