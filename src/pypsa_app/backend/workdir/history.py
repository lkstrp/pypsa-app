"""The commit history a project keeps on top of its pinned commit.

An app-owned project has a branch of its own with HEAD on it, and no branch
with commits outside HEAD is moved or deleted. A registered
folder is the user's checkout, so only a ref of the app's moves there and their
HEAD, branches and index stay as they are. Commits are built from trees, never
through `git add` or `commit`. Callers hold the project's history lock.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from itertools import chain, count
from typing import TYPE_CHECKING, BinaryIO, NamedTuple

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.workdir import git

if TYPE_CHECKING:
    from uuid import UUID

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workdir.git import ChangedFile

logger = logging.getLogger(__name__)

_HISTORY_REF = "refs/pypsa-app/history"
_BRANCHES = "refs/heads/pypsa-app/"
_SUBJECT_CHARS = 72
_SLUG_CHARS = 48
_SHA256_HEX = 64


def _clean(value: str) -> str:
    """Drop what could end a line or a field of a commit."""
    unsafe = {"Cc", "Cs", "Zl", "Zp"}
    return "".join(c for c in value if unicodedata.category(c) not in unsafe).strip()


@dataclass(frozen=True)
class Identity:
    """Who a commit is by, safe to write into a header or a trailer."""

    name: str
    email: str

    def __post_init__(self) -> None:
        for field in ("name", "email"):
            value = _clean(getattr(self, field).replace("<", "").replace(">", ""))
            object.__setattr__(self, field, value)


ASSISTANT = Identity("PyPSA assistant", "assistant@pypsa-app.invalid")


class TurnDiff(NamedTuple):
    """What the commits of a turn changed.

    `from_tree` and `to_tree` differ in the turn's own paths alone. No ref holds
    them, so ask again instead of storing them.
    """

    parent: str
    commit: str
    from_tree: str
    to_tree: str
    files: list[ChangedFile]


def history_ref(project: Project) -> str | None:
    """Return the app's own ref in a registered folder, None for an app-owned one."""
    return _HISTORY_REF if project.path is not None else None


def tip(project: Project) -> str | None:
    """Return the latest commit of the history, None without any commit."""
    ref = history_ref(project)
    found = git.resolve_ref(project, ref) if ref else None
    return found or git.resolve_ref(project, "HEAD")


def tracked_paths(project: Project) -> set[str]:
    """Return the paths in the tip's tree, empty without a commit."""
    head = tip(project)
    return set() if head is None else git.tree_paths(project, head)


def pending_paths(project: Project) -> set[str]:
    """Return the paths whose working tree differs from the tip."""
    head = tip(project)
    if head is None:
        return set()
    return git.changed_paths(project, head, git.snapshot_tree(project, head))


def commit_paths(
    project: Project,
    paths: set[str] | None,
    *,
    author: Identity,
    subject: str,
    trailers: list[tuple[str, str]],
    body: str = "",
    tree: str | None = None,
) -> str | None:
    """Commit the pending changes of `paths`, all of them for None.

    `tree` holds their new state, the working tree is read without it. Returns the
    new commit, or None when the tree would not change.
    """
    ref = history_ref(project)
    # Read ahead of the tip, so a ref that moves from here on fails the update.
    recorded = git.resolve_ref(project, ref) if ref else None
    parent = tip(project)
    if parent is None:
        return None
    tree = tree or git.snapshot_tree(project, parent)
    if paths is not None:
        own = sorted(paths & git.changed_paths(project, parent, tree))
        if not own:
            return None
        tree = git.graft_paths(project, parent, tree, own)
    if tree == git.commit_tree_of(project, parent):
        return None
    message = _message(subject, trailers, body)
    signature = (author.name or author.email or "unknown", author.email)
    if ref is not None:
        new = git.commit_tree(project, tree, parent, message, signature)
        git.update_ref(project, ref, new, recorded or "")
        return new
    branch = _own_branch(project, parent)
    new = git.commit_tree(project, tree, parent, message, signature)
    git.update_ref(project, branch, new, parent)
    _load_index(project, new)
    return new


def adopt_copy(project: Project) -> None:
    """Stand an app-owned copy of a checkout on the history it was copied with.

    The copy of a registered folder has that on the app's ref, which an app-owned
    project does not read.
    """
    copied = git.resolve_ref(project, _HISTORY_REF)
    head = copied or git.resolve_ref(project, "HEAD")
    if head is None:
        return
    _own_branch(project, head)
    if copied:
        git.delete_ref(project, _HISTORY_REF)
    _load_index(project, head)


def _load_index(project: Project, commit: str) -> None:
    if not git.load_index(project, commit):
        logger.warning(
            "The index was not updated", extra={"project_id": str(project.id)}
        )


def _slug(project: Project) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", project.name.lower()).strip("-")
    return slug[:_SLUG_CHARS].rstrip("-") or f"project-{str(project.id)[:8]}"


def branch_name(project: Project) -> str:
    """Return the branch a bundle carries, which the checkout's may differ from."""
    return f"{_BRANCHES.removeprefix('refs/heads/')}{_slug(project)}"


def write_bundle(project: Project, pin: str | None, out: BinaryIO) -> bool:
    """Write the history as a git bundle of one branch, False without any commit.

    The receiver needs `pin` and the bundle leaves out what `pin` has. A pin the
    history does not contain is ignored, which makes the bundle complete. No ref
    moves.
    """
    head = tip(project)
    if head is None:
        return False
    try:
        needed = _prerequisites(project, head, pin)
        # By hand, as `git bundle` drops a branch without new commits and names it
        # after a ref of the checkout.
        lines = ["# v2 git bundle"]
        if len(head) == _SHA256_HEX:
            # Only v3 can name an object format other than SHA-1.
            lines = ["# v3 git bundle", "@object-format=sha256"]
        lines += [f"-{sha}" for sha in needed]
        lines += [f"{head} refs/heads/{branch_name(project)}", "", ""]
        out.write("\n".join(lines).encode())
        out.flush()
        git.pack_commits(project, head, needed, out)
    except UnprocessableError as exc:
        # The error holds git's own words, which can name a host path.
        logger.warning(
            "The history was not packed",
            exc_info=True,
            extra={"project_id": str(project.id)},
        )
        msg = "The project's history could not be packed"
        raise UnprocessableError(msg) from exc
    return True


def _prerequisites(project: Project, head: str, pin: str | None) -> list[str]:
    """Return the commits a bundle of `head` leaves to its receiver."""
    found = git.resolve_ref(project, f"{pin}^{{commit}}") if pin else None
    needed = [found] if found and git.contains(project, head, found) else []
    # The checkout lacks the parents of these.
    boundary = [
        sha
        for sha in git.shallow_commits(project)
        if git.resolve_ref(project, f"{sha}^{{commit}}")
        and git.contains(project, head, sha)
        and not any(git.contains(project, known, sha) for known in needed)
    ]
    return needed + boundary


def _own_branch(project: Project, head: str) -> str:
    """Put HEAD on a branch of the project's that holds nothing outside `head`."""
    # A branch of the user's called `pypsa-app` leaves no room for names under it.
    flat = git.resolve_ref(project, _BRANCHES.rstrip("/")) is not None
    prefix = f"{_BRANCHES.rstrip('/')}-" if flat else _BRANCHES
    branch = f"{prefix}{_slug(project)}"
    names = chain([branch], (f"{branch}-{n}" for n in count(2)))
    current = git.head_branch(project)
    if current is not None:
        numbered = re.fullmatch(rf"{re.escape(branch)}-\d+", current)
        # Without the plain branch, the number is part of an earlier name.
        if current == branch or (numbered and git.resolve_ref(project, branch)):
            names = chain([current], names)
    target = next(name for name in names if _is_free(project, name, head))
    git.update_ref(project, target, head)
    if current != target:
        git.point_head(project, target)
        if (
            current is not None
            and current.startswith((_BRANCHES, prefix))
            and git.contains(project, head, current)
        ):
            git.delete_ref(project, current)
    return target


def _is_free(project: Project, branch: str, head: str) -> bool:
    """Whether moving `branch` to `head` would drop no commit."""
    return git.resolve_ref(project, branch) is None or git.contains(
        project, head, branch
    )


def _message(subject: str, trailers: list[tuple[str, str]], body: str) -> str:
    line = _clean(" ".join(subject.split()))[:_SUBJECT_CHARS].rstrip()
    block = "".join(f"{key}: {_clean(value)}\n" for key, value in trailers)
    text = f"{body.strip()}\n\n" if body else ""
    return f"{line or 'Update project'}\n\n{text}{block}"


def turn_commits(project: Project, turn_ids: list[UUID]) -> list[str]:
    """Return the commits of the turns, oldest first, without the undone turns."""
    return [commit.sha for commit in _turn_log(project, turn_ids)]


def _turn_log(project: Project, turn_ids: list[UUID]) -> list[git.LoggedCommit]:
    head = tip(project)
    if head is None or not turn_ids:
        return []
    wanted = {str(turn_id) for turn_id in turn_ids}
    grep = [f"^{key}: {turn}$" for key in ("Turn", "Undoes") for turn in wanted]
    commits = git.log_commits(project, head, grep, ("Turn", "Undoes"))
    undone = {turn for commit in commits for turn in commit.trailers["Undoes"]}
    return [c for c in commits if set(c.trailers["Turn"]) & (wanted - undone)]


def turn_diff(project: Project, turn_ids: list[UUID]) -> TurnDiff | None:
    """Return what the turns changed, leaving out commits of others in between.

    Each path goes from its state before the first turn commit that touched it
    to its state after the last. None when the turns have no commit.
    """
    commits = _turn_log(project, turn_ids)
    if not commits:
        return None
    touched = [
        (c, sorted(git.changed_paths(project, c.parent, c.sha))) for c in commits
    ]
    base = git.commit_tree_of(project, commits[0].parent)
    from_tree = to_tree = base
    # Newest first, so where two commits share a path the older start wins.
    for commit, paths in reversed(touched):
        from_tree = git.graft_paths(project, from_tree, commit.parent, paths)
    for commit, paths in touched:
        to_tree = git.graft_paths(project, to_tree, commit.sha, paths)
    return TurnDiff(
        parent=commits[0].parent,
        commit=commits[-1].sha,
        from_tree=from_tree,
        to_tree=to_tree,
        files=git.diff_summary(project, from_tree, to_tree),
    )
