"""The workdir's git state as one bundle, and its restoration from one."""

from __future__ import annotations

import contextlib
import hashlib
import subprocess
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from ._githardening import git_env
from ._rules import beneath_link, link_inside, path_problem

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path
    from typing import BinaryIO


class GitError(Exception):
    """A git command the snapshot depends on failed."""


def git(
    workdir: Path, *args: str, check: bool = True, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git on `workdir`'s own `.git`, so it never finds another repository."""
    return _run(workdir, "--git-dir=.git", *args, check=check, timeout=timeout)


def _init(workdir: Path) -> None:
    # `--git-dir` would make `init` write `core.worktree`.
    _run(workdir, "init", "-q")


def _run(
    workdir: Path, *args: str, check: bool = True, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=workdir,
        env=git_env(),
        capture_output=True,
        text=True,
        # File names need not be UTF-8.
        errors="surrogateescape",
        check=False,
        timeout=timeout,
    )
    if check and proc.returncode:
        msg = f"git {' '.join(args)}: {proc.stderr.strip()}"
        raise GitError(msg)
    return proc


_SHALLOW_REF = "refs/pypsa-app/shallow/"


def shallow_shas(workdir: Path) -> list[str]:
    """Return the boundary commits `.git/shallow` names, sorted."""
    try:
        text = (workdir / ".git" / "shallow").read_text()
    except FileNotFoundError:
        return []
    return sorted(line.strip() for line in text.splitlines() if line.strip())


def _drop_shallow_refs(workdir: Path) -> None:
    refs = git(workdir, "for-each-ref", "--format=%(refname)", _SHALLOW_REF).stdout
    for ref in refs.split():
        git(workdir, "update-ref", "-d", ref)


@contextlib.contextmanager
def _shallow_refs(workdir: Path) -> Generator[None]:
    """Hold `refs/pypsa-app/shallow/<sha>` for each boundary commit of a shallow repo.

    A bundle of a shallow repo lists HEAD as complete, so a fetch of it fails
    unless the receiver knows the boundary. The refs carry it in the bundle and go
    afterwards, as `workdir` may be the user's own repository.
    """
    _drop_shallow_refs(workdir)
    try:
        for sha in shallow_shas(workdir):
            git(workdir, "update-ref", f"{_SHALLOW_REF}{sha}", sha)
        yield
    finally:
        _drop_shallow_refs(workdir)


def has_repo(workdir: Path, *, follow_gitfile: bool = False) -> bool:
    """Whether `workdir` holds a repository of its own.

    A `.git` file counts with
    `follow_gitfile` alone. It can name any repository, so never follow one a
    guest could have written.
    """
    dot_git = workdir / ".git"
    if (dot_git / "HEAD").is_file():
        return True
    if not follow_gitfile or not dot_git.is_file():
        return False
    try:
        text = dot_git.read_text(errors="surrogateescape")
    except OSError:
        return False
    target = text.removeprefix("gitdir: ").rstrip("\r\n")
    return text.startswith("gitdir: ") and (workdir / target / "HEAD").is_file()


def _ref_there(run: Callable[..., subprocess.CompletedProcess[str]], ref: str) -> bool:
    """Whether `ref` exists, readable or not."""
    # `show-ref --exists` would need git 2.43.
    listed = run("for-each-ref", "--format=%(refname)", ref)
    # A broken ref is only named on stderr.
    return ref in listed.stdout.splitlines() or ref in listed.stderr


def head_commit(
    workdir: Path,
    ref: str | None = None,
    *,
    follow_gitfile: bool = False,
    timeout: float | None = None,
) -> str | None:
    """Return the commit HEAD names, None without a repository or before its first one.

    A `ref` that exists is read in HEAD's place. Raises `GitError` for a `.git`
    or `ref` that is there but cannot be read. `follow_gitfile` is `has_repo`'s.
    `timeout` bounds each git command, which raises `subprocess.TimeoutExpired`.
    """
    dot_git = workdir / ".git"
    followed = follow_gitfile and has_repo(workdir, follow_gitfile=True)
    try:
        # A tool VM leaves an empty `.git` mountpoint, which is no repository yet.
        if not (followed or dot_git.is_symlink()) and not any(dot_git.iterdir()):
            return None
    except FileNotFoundError:
        return None
    except OSError as exc:
        # A `.git` file names a repository elsewhere, which is not followed here.
        msg = f".git is not a readable folder: {exc.strerror}"
        raise GitError(msg) from exc
    run = partial(git, workdir, timeout=timeout)
    has_own = has_repo(workdir, follow_gitfile=follow_gitfile)
    if ref and has_own and _ref_there(run, ref):
        found = run("rev-parse", "--verify", f"{ref}^{{commit}}")
        return found.stdout.strip()
    head = run("rev-parse", "-q", "--verify", "HEAD^{commit}", check=False)
    if head.returncode == 0:
        return head.stdout.strip()
    branch = run("symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    if branch and not _ref_there(run, branch):
        return None
    msg = f"HEAD names no readable commit: {head.stderr.strip()}"
    raise GitError(msg)


def refs_digest(workdir: Path) -> str | None:
    """Return the sha256 of the bundled refs (HEAD, its branch, `refs/pypsa-app/*`).

    The result is None without a repository or commit.
    """
    head = head_commit(workdir)
    if head is None:
        return None
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    anchors = git(
        workdir, "for-each-ref", "--format=%(objectname) %(refname)", "refs/pypsa-app/"
    ).stdout
    # The `shallow` lines below already hash the boundary.
    anchors = "".join(f"{a}\n" for a in anchors.splitlines() if _SHALLOW_REF not in a)
    shallow = "".join(f"shallow {sha}\n" for sha in shallow_shas(workdir))
    text = f"HEAD {head}\nbranch {branch}\n{anchors}{shallow}"
    return hashlib.sha256(text.encode()).hexdigest()


def create_bundle(workdir: Path, dest: Path) -> None:
    """Bundle HEAD, its branch and the `refs/pypsa-app/*` anchors into `dest`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    # The branch rides along so a restore can put HEAD back on it.
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    with _shallow_refs(workdir):
        git(
            workdir,
            "bundle",
            "create",
            str(tmp),
            "HEAD",
            *([branch] if branch else []),
            "--glob=refs/pypsa-app/*",
        )
    tmp.replace(dest)


def create_thin_bundle(workdir: Path, dest: Path, pin: str) -> None:
    """Bundle the same refs as `create_bundle`, without what the commit `pin` reaches.

    The header is written here, as `git bundle create` drops every ref whose tip is
    the excluded pin.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    with _shallow_refs(workdir):
        refs = [f"{git(workdir, 'rev-parse', 'HEAD').stdout.strip()} HEAD"]
        refs += git(
            workdir,
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            *([branch] if branch else []),
            "refs/pypsa-app/",
        ).stdout.splitlines()
        tips = [ref.split(" ", 1)[0] for ref in refs]
        header = "\n".join(["# v2 git bundle", f"-{pin}", *refs])
        revs = "\n".join([*tips, f"^{pin}"])
        try:
            with tmp.open("wb") as out:
                out.write(f"{header}\n\n".encode())
                out.flush()
                _pack(workdir, f"{revs}\n", out)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


def _pack(workdir: Path, revs: str, out: BinaryIO) -> None:
    """Append a thin pack of `revs` to `out`."""
    args = ["pack-objects", "--revs", "--thin", "--stdout", "--delta-base-offset", "-q"]
    proc = subprocess.run(  # noqa: S603
        ["git", "--git-dir=.git", *args],  # noqa: S607
        cwd=workdir,
        env=git_env(),
        input=revs.encode(),
        stdout=out,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode:
        msg = f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}"
        raise GitError(msg)


def has_commit(workdir: Path, sha: str) -> bool:
    """Whether the workdir's repository holds the commit, False without one."""
    if not has_repo(workdir):
        return False
    return not git(
        workdir, "cat-file", "-e", f"{sha}^{{commit}}", check=False
    ).returncode


def lacks_prerequisites(workdir: Path, bundle: Path) -> bool:
    """Whether the bundle builds on a commit the workdir's repository does not hold."""
    needed = []
    with bundle.open("rb") as lines:
        for line in lines:
            if line == b"\n":
                break
            if line.startswith(b"-"):
                needed.append(line[1:].split()[0].decode())
    return not all(has_commit(workdir, sha) for sha in needed)


def origin_url(workdir: Path) -> str | None:
    # Without one `config --get` still answers, from the user's global config.
    if not has_repo(workdir):
        return None
    proc = git(workdir, "config", "--get", "remote.origin.url", check=False)
    return proc.stdout.strip() or None


def _bundle_heads(workdir: Path, bundle: Path) -> dict[str, str]:
    out = git(workdir, "bundle", "list-heads", str(bundle)).stdout
    return {ref: sha for sha, ref in (line.split(" ", 1) for line in out.splitlines())}


def bundle_shallow_shas(workdir: Path, bundle: Path) -> list[str]:
    """Return the boundary commits the bundle's refs carry, sorted."""
    return sorted(
        ref.removeprefix(_SHALLOW_REF)
        for ref in _bundle_heads(workdir, bundle)
        if ref.startswith(_SHALLOW_REF)
    )


def restore(
    workdir: Path,
    bundle: Path,
    origin: str | None,
    pinned_ref: str | None,
) -> None:
    """Rebuild the repository from `bundle`."""
    # A tool VM leaves an empty `.git` mountpoint, which is no repository yet.
    if not (workdir / ".git" / "HEAD").exists():
        _init(workdir)
    shallow = bundle_shallow_shas(workdir, bundle)
    if shallow:
        # The boundary must be known before the fetch, or it rejects the bundle.
        (workdir / ".git" / "shallow").write_text("".join(f"{s}\n" for s in shallow))
    elif (workdir / ".git" / "shallow").exists():
        # The fetch skips commits it already has, so take the missing parents first.
        git(workdir, "bundle", "unbundle", str(bundle))
        (workdir / ".git" / "shallow").unlink()
    # HEAD too, as a detached HEAD names no ref.
    git(
        workdir,
        # Detached maintenance would still replace packs while the caller reads them.
        "-c",
        "maintenance.autoDetach=false",
        "-c",
        "gc.autoDetach=false",
        "fetch",
        "-q",
        "--update-head-ok",
        "--no-recurse-submodules",
        str(bundle),
        "+refs/*:refs/*",
        "HEAD",
    )
    heads = _bundle_heads(workdir, bundle)
    have = git(workdir, "for-each-ref", "--format=%(refname)").stdout.split()
    for ref in have:
        if ref not in heads:
            git(workdir, "update-ref", "-d", ref)
    head = heads.get("HEAD")
    if head is None:
        return
    branches = sorted(
        r for r, sha in heads.items() if sha == head and r.startswith("refs/heads/")
    )
    preferred = [
        b for b in branches if pinned_ref in (b, b.removeprefix("refs/heads/"))
    ]
    if branch := next(iter(preferred or branches), None):
        git(workdir, "symbolic-ref", "HEAD", branch)
    else:
        git(workdir, "update-ref", "--no-deref", "HEAD", head)
    git(workdir, "reset", "-q", "--soft", head)
    if origin:
        if git(workdir, "remote", "get-url", "origin", check=False).returncode:
            git(workdir, "remote", "add", "origin", origin)
        else:
            git(workdir, "remote", "set-url", "origin", origin)
    git(workdir, "read-tree", "HEAD")


_LINK_MODE = "120000"
# The hub's limits on a link, `PathText` and `LinkTarget` of its publish body.
_MAX_LINK_PATH = 512
_MAX_LINK_TARGET = 1024


@dataclass(frozen=True)
class HeadState:
    """What the checkout's latest commit holds."""

    sha: str
    tracked: frozenset[str]
    links: dict[str, str]


def _sendable(path: str, target: str) -> bool:
    """Whether a snapshot can carry the link, one it refuses would fail the publish."""
    try:
        f"{path}{target}".encode()
    except UnicodeEncodeError:
        return False
    if len(path) > _MAX_LINK_PATH or len(target) > _MAX_LINK_TARGET:
        return False
    return path_problem(path) is None


def head_state(workdir: Path, ref: str | None = None) -> HeadState | None:
    """Return the state of the commit `head_commit` names, None without one.

    The paths and links are those of the commit's tree, not of the index.
    """
    sha = head_commit(workdir, ref)
    if sha is None:
        return None
    tracked: set[str] = set()
    links: dict[str, str] = {}
    for line in git(workdir, "ls-tree", "-r", "-z", sha).stdout.split("\0"):
        meta, _, path = line.partition("\t")
        if not path:
            continue
        mode, _kind, blob = meta.split(" ")
        tracked.add(path)
        if mode == _LINK_MODE:
            target = git(workdir, "cat-file", "blob", blob).stdout
            if _sendable(path, target) and link_inside(path, target):
                links[path] = target
    # Git tracks nothing beneath a link, but a crafted tree can.
    links = {p: t for p, t in links.items() if not beneath_link(p, links)}
    return HeadState(sha, frozenset(tracked), links)
