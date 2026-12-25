"""The workdir's git state as one bundle, and its restoration from one."""

from __future__ import annotations

import contextlib
import hashlib
import subprocess
from typing import TYPE_CHECKING

from ._githardening import git_env

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path
    from typing import BinaryIO


class GitError(Exception):
    """A git command the snapshot depends on failed."""


def git(
    workdir: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run git on `workdir`'s own `.git`, so it never finds another repository."""
    return _run(workdir, "--git-dir=.git", *args, check=check)


def _init(workdir: Path) -> None:
    # `--git-dir` would make `init` write `core.worktree`.
    _run(workdir, "init", "-q")


def _run(
    workdir: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=workdir,
        env=git_env(),
        capture_output=True,
        text=True,
        check=False,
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


def _has_repo(workdir: Path) -> bool:
    # Without it `config --get` still answers, from the user's global config.
    return (workdir / ".git" / "HEAD").is_file()


def refs_digest(workdir: Path) -> str | None:
    """Return the sha256 of the bundled refs (HEAD, its branch, `refs/pypsa-app/*`).

    The result is None without a repository or commit.
    """
    if not _has_repo(workdir):
        return None
    head = git(workdir, "rev-parse", "-q", "--verify", "HEAD", check=False)
    if head.returncode or not head.stdout.strip():
        return None
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    anchors = git(
        workdir, "for-each-ref", "--format=%(objectname) %(refname)", "refs/pypsa-app/"
    ).stdout
    # The `shallow` lines below already hash the boundary.
    anchors = "".join(f"{a}\n" for a in anchors.splitlines() if _SHALLOW_REF not in a)
    shallow = "".join(f"shallow {sha}\n" for sha in shallow_shas(workdir))
    text = f"HEAD {head.stdout.strip()}\nbranch {branch}\n{anchors}{shallow}"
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
        # A turn anchor is a tree, and only `^<tree>` keeps the pin's files out of it.
        pin_tree = git(workdir, "rev-parse", "--verify", f"{pin}^{{tree}}").stdout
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
        revs = "\n".join([*tips, f"^{pin}", f"^{pin_tree.strip()}"])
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
    if not _has_repo(workdir):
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
    if not _has_repo(workdir):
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
) -> set[str]:
    """Rebuild the repository from `bundle` and return the paths HEAD tracks."""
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
        return set()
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
    names = git(workdir, "ls-files", "-z").stdout
    return {n for n in names.split("\0") if n}


_LINK_MODE = "120000"


def tracked_links(workdir: Path) -> dict[str, str]:
    """Return the symlinks the index tracks, by path, with their target text."""
    links: dict[str, str] = {}
    for line in git(workdir, "ls-files", "-s", "-z").stdout.split("\0"):
        meta, _, path = line.partition("\t")
        mode, _, rest = meta.partition(" ")
        if mode == _LINK_MODE and path:
            blob = rest.split(" ", 1)[0]
            links[path] = git(workdir, "cat-file", "blob", blob).stdout
    return links
