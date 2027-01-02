"""Git access to a project's workflow checkout.

The one module in pypsa-app that shells out to git. The project workdir is the
checkout, so commands here run in `project_dir(project)`.

Reading leaves the working tree, the real index, HEAD and every ref as they are,
and writes only objects. `restore_paths` rewrites working-tree files, and the
commit, ref, HEAD and index writers serve `workdir/history.py`, which decides
what they may move.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, BinaryIO, Literal, NamedTuple

from pypsa_app.backend.errors import (
    BlobGoneError,
    ErrorCode,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.process.command import (
    GIT_APP_EMAIL,
    GIT_APP_NAME,
    GIT_TIMEOUT,
    MAX_OUTPUT,
    run_git,
)
from pypsa_app.backend.utils.uploads import max_upload_bytes
from pypsa_app.backend.workdir.paths import (
    EXCLUDE_LINES,
    RUN_FILES,
    RUN_FOLDERS_GLOB,
    UPLOADS_DIR,
    has_git,
    is_checkout,
    project_dir,
    unrestored_links_file,
)
from pypsa_app.backend.workdir.tree import store_file
from runner.plugin.pypsa_app_snapshot import (
    MAX_TARGET_BYTES,
    NOT_THERE,
    GitError,
    climbs_after_name,
    decode_symlink_target,
    head_commit,
    link_text,
    open_parent,
    read_guest_stat,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.process.command import CommandResult


_Status = Literal["added", "modified", "deleted", "renamed"]

_CHUNK_BYTES = 1 << 20
# Blobs up to this size are stored together, a larger one by a process of its own.
_SMALL_BLOB_BYTES = 1 << 20
_SPOOL_BYTES = 64 << 20
# The largest file `show_file` returns.
_MAX_SHOWN_BYTES = 16 << 20

_LFS_POINTER_BYTES = 1024
_LFS_POINTER = re.compile(
    rb"version https://git-lfs\.github\.com/spec/v1\n"
    rb"oid sha256:([0-9a-f]{64})\nsize (\d+)\n"
)

_STATUS_MAP: dict[str, _Status] = {"A": "added", "M": "modified", "D": "deleted"}


class ProjectFileError(UnprocessableError):
    """A file the history cannot take, until the user changes the file."""

    code = ErrorCode.PROJECT_FILE_REFUSED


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
    if not has_git(project):
        return None
    branch = _git(project, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return branch if branch and branch != "HEAD" else None


def commit_tree_of(project: Project, committish: str) -> str:
    """Tree SHA of a commit or tree, so callers pass either interchangeably."""
    return _git(
        project, "rev-parse", f"{committish}^{{tree}}", isolated=True
    ).stdout.strip()


def snapshot_tree(project: Project, seed: str = "HEAD") -> str:
    """Tree SHA of the current working tree, built through a throwaway index.

    The files are read and hashed here, so no content filter, attribute or host
    setting changes what is stored. The repo's .gitignore and .git/info/exclude
    are honoured, so results/resources/.snakemake, the app's own files and the
    uploaded networks never enter the tree. A link into the content store counts
    as its file. A top-level host symlink leading out of the project (a shared-dir
    link) is left out unless `seed` tracks a link there.

    The index starts from `seed` rather than empty: a workflow may track dozens
    of files under ignored directories (data/*.csv, benchmarks/.gitkeep), which
    would otherwise diff as deleted. Seeded, the ignore rules apply only to
    untracked files, as they do in a real checkout. What the user's own commits
    track in a registered folder counts as tracked too. A file that a sparse
    checkout left out keeps its seed entry, and so does a link that a rebuild could
    not restore as committed, until someone changes it.

    A file above the upload limit is refused, and so is a tree that takes longer to
    read than a git command may run: code in the project's VM decides what is there.

    git never looks inside a nested repository, whose config can name commands
    to run, so the only gitlinks in the tree are the seed's own submodule pins.
    """
    with (
        _throwaway_index() as env,
        tempfile.TemporaryDirectory(prefix="pypsa-app-blobs-") as spool,
    ):
        _git(project, "read-tree", seed, env=env, isolated=True)
        seeded = _index_entries(project, env)
        pins = _drop_gitlinks(project, env)
        algorithm = _git(
            project, "rev-parse", "--show-object-format", isolated=True
        ).stdout.strip()
        known = {sha for _, sha in seeded.values()}
        blobs = _BlobWriter(project, algorithm, known, Path(spool))
        unrestored = _unrestored_links(project)
        missing: list[str] = []
        changed: list[str] = []
        for path in _listed_paths(project, env):
            old = seeded.get(path)
            if old is not None and unrestored.get(path) == [
                old.sha,
                _link_state(project, path),
            ]:
                continue
            entry = _read_entry(project, path, old, blobs)
            if entry is None:
                if old is not None:
                    missing.append(path)
            elif entry != old:
                changed.append(f"{entry.mode} {entry.sha}\t{path}\0")
        blobs.flush()
        skipped = _sparse_paths(project) if missing else set()
        zero = "0" * blobs.sha_length
        deleted = [f"0 {zero}\t{path}\0" for path in missing if path not in skipped]
        if deleted or changed:
            # Deletions first, so a folder can take the place of a file.
            _git(
                project,
                "update-index",
                "-z",
                "--index-info",
                env=env,
                stdin=os.fsencode("".join(deleted + changed)),
                isolated=True,
            )
        _restore_gitlinks(project, pins, env)
        # A sparse partial clone lacks the blobs it left out.
        args = ("write-tree", "--missing-ok")
        return _git(project, *args, env=env, isolated=True).stdout.strip()


@contextlib.contextmanager
def _throwaway_index() -> Generator[dict[str, str]]:
    """Yield the environment naming an index of its own, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="pypsa-app-git-") as index_dir:
        yield {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}


class _Entry(NamedTuple):
    """Mode and object id of one tree entry."""

    mode: str
    sha: str


def _index_entries(project: Project, env: dict[str, str]) -> dict[str, _Entry]:
    """Return every entry of the index as {path: entry}."""
    listed = _git(
        project, "ls-files", "-s", "-z", env=env, exact=True, isolated=True
    ).stdout
    entries = {}
    for line in filter(None, listed.split("\0")):
        meta, path = line.split("\t", 1)
        mode, sha, _stage = meta.split()
        entries[path] = _Entry(mode, sha)
    return entries


def _sparse_paths(project: Project) -> set[str]:
    """Return the tracked paths the user's sparse checkout keeps off the disk."""
    listed = _git(project, "ls-files", "-t", "-z", exact=True, isolated=True).stdout
    return {p[2:] for p in listed.split("\0") if p.startswith("S ")}


def _link_state(project: Project, path: str) -> str | None:
    """Return the target of the link at `path`, empty for nothing, None for a file."""
    leaf = project_dir(project) / path
    return link_text(leaf) or (None if os.path.lexists(leaf) else "")


def note_unrestored_links(project: Project, placed: dict[str, str]) -> None:
    """Record the links of HEAD that a rebuild left out or placed with other text.

    A snapshot has no link out of the project and stores the others normalised, so
    without this they would read as deleted or changed. `placed` are the targets of
    the links it holds.
    """
    noted = {}
    if head := resolve_ref(project, "HEAD"):
        for path, entry in _tree_entries(project, head).items():
            if entry.mode != "120000":
                continue
            state = _link_state(project, path)
            committed = os.fsdecode(_blob_bytes(project, entry.sha))
            # Any other text or a file there is the user's.
            if state == "" or (state != committed and state == placed.get(path, "")):
                noted[path] = [entry.sha, state]
    record = unrestored_links_file(project_dir(project))
    if noted:
        record.write_text(json.dumps(noted))
    else:
        record.unlink(missing_ok=True)


def _unrestored_links(project: Project) -> dict[str, list[str]]:
    """Return `{path: [committed blob, target left on disk]}` of the last rebuild."""
    try:
        return dict(json.loads(unrestored_links_file(project_dir(project)).read_text()))
    except (OSError, ValueError, TypeError):
        return {}


def _listed_paths(project: Project, env: dict[str, str]) -> list[str]:
    """Return the tracked paths and the untracked ones no rule excludes.

    `.git/info/exclude` hides the run folders from the user's git status, so only a
    .gitignore that ignores the folder itself leaves the app's files in it out. A
    nested repository is listed as `path/` and left out.
    """
    excludes = [f"--exclude={line}" for line in (*EXCLUDE_LINES, f"/{UPLOADS_DIR}/")]
    # These outrank a .gitignore, but git never enters a folder one ignores.
    own = [f"--exclude=!/{RUN_FOLDERS_GLOB}/{name}" for name in RUN_FILES]
    run_folders = ("--exclude-per-directory=.gitignore", *excludes, *own)
    paths: list[str] = []
    for args in (
        ("-z",),
        ("-z", "--others", "--exclude-standard", *excludes),
        ("-z", "--others", *run_folders, "--", f":(glob){RUN_FOLDERS_GLOB}/**"),
    ):
        listed = _git(
            project, "ls-files", *args, env=env, exact=True, isolated=True
        ).stdout
        paths += [p for p in listed.split("\0") if p and not p.endswith("/")]
    # The user commits to a HEAD of their own there, which may track ignored files.
    if project.path is not None and (head := resolve_ref(project, "HEAD")):
        paths += _tree_entries(project, head)
    return list(dict.fromkeys(paths))


class _BlobWriter:
    """Name the blob of some content, storing it unless the repo is known to have it.

    Small blobs wait in the `spool` folder until `flush` stores them all.
    """

    def __init__(
        self, project: Project, algorithm: str, known: set[str], spool: Path
    ) -> None:
        self._project = project
        self._algorithm = algorithm
        self._known = known
        self._spool = spool
        self._waiting: list[Path] = []
        self._waiting_bytes = 0
        self._stored: dict[Path, str] = {}
        self._max_bytes = max_upload_bytes()
        self._deadline = time.monotonic() + GIT_TIMEOUT
        self.sha_length = hashlib.new(algorithm).digest_size * 2

    def data(self, data: bytes) -> str:
        digest = hashlib.new(self._algorithm, b"blob %d\0" % len(data))
        digest.update(data)
        sha = digest.hexdigest()
        if sha not in self._known:
            waiting = self._spool / str(len(self._waiting))
            waiting.write_bytes(data)
            self._waiting.append(waiting)
            self._waiting_bytes += len(data)
            self._known.add(sha)
            if self._waiting_bytes > _SPOOL_BYTES:
                self.flush()
        return sha

    def flush(self) -> None:
        """Store the waiting blobs with one git process."""
        if not self._waiting:
            return
        _git(
            self._project,
            "hash-object",
            "-w",
            "--no-filters",
            "--stdin-paths",
            stdin=os.fsencode("".join(f"{path}\n" for path in self._waiting)),
            isolated=True,
        )
        for path in self._waiting:
            path.unlink()
        self._waiting = []
        self._waiting_bytes = 0

    def stored(self, target: Path, path: str) -> str:
        """Name the blob of the store file a link at `path` names, read only once."""
        if target not in self._stored:
            with target.open("rb", buffering=0) as file:
                self._stored[target] = self.file(file, path)
        return self._stored[target]

    def file(self, file: BinaryIO, path: str) -> str:
        """Name the blob of the unbuffered file at `path`, read from its start."""
        size = os.fstat(file.fileno()).st_size
        if size > self._max_bytes:
            limit = self._max_bytes >> 20
            msg = (
                f"{path!r} is larger than the {limit} MB the project's history takes. "
                "Move it out of the project or add it to .gitignore."
            )
            raise ProjectFileError(msg)
        self._check_time()
        data = b""
        room = _SMALL_BLOB_BYTES + 1
        while chunk := file.read(room - len(data)):
            data += chunk
        if len(data) < room:
            return self.data(data)
        file.seek(0)
        digest = hashlib.new(self._algorithm, b"blob %d\0" % size)
        while chunk := file.read(_CHUNK_BYTES):
            digest.update(chunk)
            self._check_time()
        file.seek(0)
        sha = digest.hexdigest()
        if sha in self._known:
            return sha
        # git's own id, as a file may have changed since it was hashed.
        sha = _git(
            self._project,
            "hash-object",
            "-w",
            "--no-filters",
            "--stdin",
            stdin=file,
            isolated=True,
        ).stdout.strip()
        self._known.add(sha)
        return sha

    def _check_time(self) -> None:
        if time.monotonic() > self._deadline:
            msg = "The project's files took too long to read"
            raise UnavailableError(msg)


def _read_entry(
    project: Project, path: str, old: _Entry | None, blobs: _BlobWriter
) -> _Entry | None:
    """Return the tree entry of what is on disk at `path`, None for nothing to store."""
    root = project_dir(project)
    try:
        with open_parent(root, path) as (folder, name):
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=folder,
                )
            except OSError as exc:
                if exc.errno != errno.ELOOP:
                    raise
                target = os.readlink(name, dir_fd=folder)
                return _link_entry(root, path, target, old, blobs, host=True)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return None
        with os.fdopen(fd, "rb", buffering=0) as file:
            guest = read_guest_stat(root / path)
            if guest is not None and stat.S_ISLNK(guest.mode):
                text = None
                if st.st_size <= MAX_TARGET_BYTES:
                    text = decode_symlink_target(file.read(MAX_TARGET_BYTES))
                    file.seek(0)
                if text is not None:
                    return _link_entry(root, path, text, old, blobs, host=False)
            mode = st.st_mode if guest is None else guest.mode
            executable = mode & stat.S_IXUSR
            return _Entry("100755" if executable else "100644", blobs.file(file, path))
    except OSError as exc:
        # ENXIO is a socket, which git does not store either.
        if exc.errno in NOT_THERE or exc.errno == errno.ENXIO:
            return None
        if exc.errno in {errno.EACCES, errno.EPERM}:
            msg = (
                f"The app has no permission to read {path!r}. "
                "Make it readable or move it out of the project."
            )
            raise ProjectFileError(msg) from exc
        msg = f"{path!r} could not be read"
        raise UnprocessableError(msg) from exc


def _link_entry(
    root: Path,
    path: str,
    target: str,
    old: _Entry | None,
    blobs: _BlobWriter,
    *,
    host: bool,
) -> _Entry | None:
    """Return the entry of a link: its store file's content, else the link itself."""
    # A link to another link of the project stays a link, wherever that one leads.
    chained = ((root / path).parent / target).is_symlink()
    try:
        stored = None if chained else store_file(root / path, target)
    except BlobGoneError:
        return None
    if stored is not None:
        # The store keeps no mode, so the seed's stands.
        mode = "100755" if old is not None and old.mode == "100755" else "100644"
        return _Entry(mode, blobs.stored(stored, path))
    tracked = old is not None and old.mode == "120000"
    if host and not tracked and "/" not in path and _leads_outside(root, path, target):
        return None
    return _Entry("120000", blobs.data(os.fsencode(target)))


def _leads_outside(root: Path, path: str, target: str) -> bool:
    """Whether a link to `target` at `path` would point out of the project."""
    root = root.resolve()
    resolved = os.path.realpath(root / PurePosixPath(path).parent / target)
    return not Path(resolved).is_relative_to(root)


def _may_lead_outside(root: Path, path: str, target: str) -> bool:
    """Whether a link to `target` at `path` points out of the project, or ever could.

    A `..` after a name climbs from wherever a link of that name leads, so each of two
    links can stay inside alone and leave the project together.
    """
    return climbs_after_name(target) or _leads_outside(root, path, target)


def _drop_gitlinks(project: Project, env: dict[str, str]) -> dict[str, str]:
    """Remove every gitlink from the index, return them as {path: sha}."""
    gitlinks = _gitlinks(project, env)
    if gitlinks:
        literal = {**env, "GIT_LITERAL_PATHSPECS": "1"}
        _git(
            project,
            "update-index",
            "--force-remove",
            "--",
            *gitlinks,
            env=literal,
            isolated=True,
        )
        # `--force-remove` exits 0 for a path it does not find.
        if _gitlinks(project, env):
            msg = "A submodule could not be left out of the snapshot."
            raise UnprocessableError(msg)
    return gitlinks


def _gitlinks(project: Project, env: dict[str, str]) -> dict[str, str]:
    """Return every gitlink in the index as {path: sha}."""
    return {
        path: entry.sha
        for path, entry in _index_entries(project, env).items()
        if entry.mode == "160000"
    }


def _restore_gitlinks(
    project: Project, gitlinks: dict[str, str], env: dict[str, str]
) -> None:
    """Put gitlinks back, except where the folder is gone, a symlink or plain files.

    A folder that a sparse checkout left out is not gone.
    """
    if not gitlinks:
        return
    listed = _git(project, "ls-files", "-z", env=env, exact=True, isolated=True).stdout
    files = set(listed.split("\0"))
    folders = {str(parent) for f in files for parent in PurePosixPath(f).parents}
    root = project_dir(project).resolve()
    absent = {path for path in gitlinks if not os.path.lexists(root / path)}
    skipped = absent & _sparse_paths(project) if absent else set()
    entries = []
    for path, sha in gitlinks.items():
        parents = {str(parent) for parent in PurePosixPath(path).parents}
        folder = root / path
        real = folder.is_dir() and folder.resolve() == folder
        present = real or path in skipped
        if present and path not in files | folders and not parents & files:
            entries += ["--cacheinfo", f"160000,{sha},{path}"]
    if entries:
        literal = {**env, "GIT_LITERAL_PATHSPECS": "1"}
        _git(project, "update-index", "--add", *entries, env=literal, isolated=True)


def diff_summary(project: Project, from_tree: str, to_tree: str) -> list[ChangedFile]:
    """Return changed files between two trees, rename-detected, sorted by path.

    The paths name the files exactly, so `printable_path` has to pass each one that
    leaves the app.
    """
    diff = ("diff", "-M", "-z", from_tree, to_tree)
    name_status = _git(
        project, *diff, "--name-status", exact=True, isolated=True
    ).stdout
    numstat = _git(project, *diff, "--numstat", exact=True, isolated=True).stdout
    counts = _parse_numstat(numstat)
    changes = []
    for status, old_path, path in _parse_name_status(name_status):
        additions, deletions = counts.get(path, (0, 0))
        changes.append(ChangedFile(path, status, additions, deletions, old_path))
    return sorted(changes, key=lambda change: change.path)


def printable_path(path: str) -> str:
    """Return `path` as text JSON can hold, a byte that is not UTF-8 replaced."""
    return os.fsencode(path).decode(errors="replace")


def graft_paths(project: Project, base: str, source: str, paths: list[str]) -> str:
    """Return ``base`` with ``paths`` taken from ``source``, absent where source is.

    Each path names one file. An entry of ``base`` that a taken file needs out of
    its way, a file for a folder or the reverse, goes too.
    """
    if not paths:
        return base
    wanted = set(paths)
    found = _tree_entries(project, source)
    zero = "0" * len(commit_tree_of(project, base))
    # Removals first, so a folder can take the place of a file.
    lines = [f"0 {zero}\t{path}\0" for path in sorted(wanted - found.keys())]
    lines += [
        f"{found[path].mode} {found[path].sha}\t{path}\0"
        for path in sorted(wanted & found.keys())
    ]
    with _throwaway_index() as env:
        _git(project, "read-tree", base, env=env, isolated=True)
        _git(
            project,
            "update-index",
            "-z",
            "--index-info",
            env=env,
            stdin=os.fsencode("".join(lines)),
            isolated=True,
        )
        args = ("write-tree", "--missing-ok")
        return _git(project, *args, env=env, isolated=True).stdout.strip()


def changed_paths(project: Project, from_tree: str, to_tree: str) -> set[str]:
    """Return the paths that differ between two trees, both sides of a rename."""
    out = _git(
        project,
        "diff-tree",
        "-r",
        "-z",
        "--name-only",
        "--no-renames",
        from_tree,
        to_tree,
        exact=True,
        isolated=True,
    ).stdout
    return {p for p in out.split("\0") if p}


def unread_paths(project: Project, from_tree: str, to_tree: str) -> set[str]:
    """Return the paths that differ and that `snapshot_tree` keeps as its seed has them.

    Those are submodule pins and the files a sparse checkout left off the disk.
    """
    changed = changed_paths(project, from_tree, to_tree)
    if not changed:
        return set()
    pins = {
        path
        for tree in (from_tree, to_tree)
        for path, entry in _tree_entries(project, tree).items()
        if entry.mode == "160000"
    }
    root = project_dir(project)
    # A file on the disk is read, even one the index marks as skipped.
    skipped = {
        path
        for path in changed & _sparse_paths(project)
        if not os.path.lexists(root / path)
    }
    return changed & pins | skipped


def edited_paths(project: Project, from_tree: str, to_tree: str) -> set[str]:
    """Return the paths that differ by more than what a checkout's filters change.

    Leaves out files that differ in line endings alone, and a Git LFS file whose
    pointer `from_tree` holds. Judged by the stored content, as running a filter
    would run a command that the repo's config names.
    """
    out = _git(
        project,
        "diff-tree",
        "-r",
        "-z",
        "--numstat",
        "--no-renames",
        "--ignore-cr-at-eol",
        from_tree,
        to_tree,
        exact=True,
        isolated=True,
    ).stdout
    paths = {line.split("\t", 2)[2] for line in out.split("\0") if line}
    old, new = _tree_entries(project, from_tree), _tree_entries(project, to_tree)
    return {
        path
        for path in paths
        if path not in old
        or path not in new
        or old[path].mode != new[path].mode
        # A submodule pin names no blob here.
        or old[path].mode == "160000"
        or not _is_lfs_content(project, old[path].sha, new[path].sha)
    }


def lfs_paths(project: Project, tree: str, paths: set[str]) -> set[str]:
    """Return those of `paths` that `tree` holds as a Git LFS pointer only."""
    return {
        path
        for path, entry in _tree_entries(project, tree).items()
        if path in paths
        and entry.mode != "160000"
        and _lfs_pointer(project, entry.sha) is not None
    }


def _blob_size(project: Project, sha: str) -> int:
    return int(_git(project, "cat-file", "-s", sha, isolated=True).stdout)


def _lfs_pointer(project: Project, sha: str) -> re.Match[bytes] | None:
    if _blob_size(project, sha) > _LFS_POINTER_BYTES:
        return None
    return _LFS_POINTER.fullmatch(_blob_bytes(project, sha))


def _is_lfs_content(project: Project, pointer: str, content: str) -> bool:
    """Whether blob `pointer` is the Git LFS pointer to what blob `content` holds."""
    found = _lfs_pointer(project, pointer)
    if found is None or int(found[2]) != _blob_size(project, content):
        return False
    with tempfile.TemporaryFile() as file:
        _git(project, "cat-file", "blob", content, stdout=file, isolated=True)
        file.seek(0)
        return hashlib.file_digest(file, "sha256").hexdigest() == found[1].decode()


def resolve_ref(project: Project, ref: str) -> str | None:
    """Return the object `ref` names, or None without that ref or a repository."""
    result = _git(
        project, "rev-parse", "--verify", "--quiet", ref, check=False, isolated=True
    )
    return result.stdout.strip() or None if result.ok else None


def head_branch(project: Project) -> str | None:
    """Return the full ref HEAD is on, born or not, None when detached."""
    result = _git(
        project, "symbolic-ref", "--quiet", "HEAD", check=False, isolated=True
    )
    return result.stdout.strip() or None if result.ok else None


def commit_tree(
    project: Project,
    tree: str,
    parents: Sequence[str],
    message: str,
    signature: tuple[str, str],
) -> str:
    """Return a new commit of `tree` on `parents`, moving no ref.

    `signature` is the author's name and email. The committer is always the app.
    """
    name, email = signature
    env = {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": GIT_APP_NAME,
        "GIT_COMMITTER_EMAIL": GIT_APP_EMAIL,
    }
    return _git(
        project,
        "commit-tree",
        tree,
        *(arg for parent in parents for arg in ("-p", parent)),
        "-F",
        "-",
        env=env,
        stdin=message.encode(errors="replace"),
        isolated=True,
    ).stdout.strip()


def update_ref(project: Project, ref: str, new: str, old: str | None = None) -> None:
    """Point `ref` at `new`, refused when `old` is given and no longer its value.

    An empty `old` requires that the ref does not exist yet.
    """
    expected = [] if old is None else [old]
    _git(project, "update-ref", "--no-deref", ref, new, *expected, isolated=True)


def update_refs(project: Project, updates: Sequence[tuple[str, str, str]]) -> None:
    """Move each (ref, new, expected old) in one transaction, all or none.

    An empty old requires that the ref does not exist yet.
    """
    lines = "".join(
        f"update {ref} {new} {old or '0' * len(new)}\n" for ref, new, old in updates
    )
    args = ("update-ref", "--no-deref", "--stdin")
    _git(project, *args, stdin=lines.encode(), isolated=True)


def list_refs(project: Project, prefix: str) -> list[str]:
    """Return the refs below `prefix`."""
    args = ("for-each-ref", "--format=%(refname)", prefix)
    return _git(project, *args, isolated=True).stdout.splitlines()


def delete_ref(project: Project, ref: str) -> None:
    """Remove a ref."""
    _git(project, "update-ref", "--no-deref", "-d", ref, isolated=True)


def contains(project: Project, commit: str, other: str) -> bool:
    """Whether `commit` has every commit of `other`."""
    missing = _git(
        project, "rev-list", "--max-count=1", other, f"^{commit}", "--", isolated=True
    )
    return not missing.stdout.strip()


def shallow_commits(project: Project) -> list[str]:
    """Return the commits whose parents a shallow checkout lacks, sorted."""
    root = project_dir(project)
    if not is_checkout(root, follow_gitfile=project.path is not None):
        return []
    shallow = git_path(root, "shallow")
    # A linked worktree keeps the file in a git dir outside the folder.
    if shallow.is_relative_to(root):
        base, rel = root, shallow.relative_to(root).as_posix()
    else:
        base, rel = shallow.parent, shallow.name
    try:
        with open_parent(base, rel) as (folder, name):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=folder), "rb") as file:
                text = file.read().decode(errors="replace")
    except OSError as exc:
        if exc.errno in NOT_THERE:
            return []
        msg = "The project's git state could not be read"
        raise UnprocessableError(msg) from exc
    return sorted(
        line for line in text.split() if re.fullmatch(r"[0-9a-f]{40,64}", line)
    )


def pack_commits(project: Project, tip: str, without: list[str], out: BinaryIO) -> None:
    """Append a pack of what `tip` has and the `without` commits lack to `out`.

    Its deltas may build on objects of the `without` commits.
    """
    revs = "".join(f"{rev}\n" for rev in (tip, *(f"^{sha}" for sha in without)))
    _git(
        project,
        "pack-objects",
        "--revs",
        "--thin",
        "--stdout",
        "--delta-base-offset",
        "-q",
        stdin=revs.encode(),
        stdout=out,
        isolated=True,
    )


def point_head(project: Project, branch: str) -> None:
    """Put HEAD on a branch without touching the index or the files."""
    _git(project, "symbolic-ref", "HEAD", branch, isolated=True)


def load_index(project: Project, treeish: str) -> bool:
    """Make the real index match `treeish`, False when git could not write it."""
    # `--reset` keeps the skip-worktree bits of a sparse checkout.
    args = ("read-tree", "--reset", treeish)
    return _git(project, *args, check=False, isolated=True).ok


class LoggedCommit(NamedTuple):
    """One commit of a history walk with the values of the trailers asked for."""

    sha: str
    parent: str
    trailers: dict[str, list[str]]


def log_commits(
    project: Project, tip: str, grep: list[str], keys: tuple[str, ...]
) -> list[LoggedCommit]:
    """Return the commits below `tip` with a message line matching a `grep`.

    Only first parents are followed, so what the user merged never shows up.
    Oldest first. `keys` names the trailers to read from each.
    """
    fields = "".join(
        f"%x00%(trailers:key={key},valueonly,unfold,separator=%x01)" for key in keys
    )
    out = _git(
        project,
        "log",
        "--reverse",
        "--topo-order",
        "--first-parent",
        "--basic-regexp",
        "--no-show-signature",
        "--no-notes",
        "--encoding=UTF-8",
        "-z",
        f"--format=%H%x00%P{fields}",
        *(f"--grep={pattern}" for pattern in grep),
        tip,
        "--",
        isolated=True,
    ).stdout
    tokens = out.split("\0")
    width = 2 + len(keys)
    commits = []
    for start in range(0, len(tokens) - width + 1, width):
        sha, parents, *values = tokens[start : start + width]
        trailers = {
            key: [v.strip() for v in value.split("\x01") if v.strip()]
            for key, value in zip(keys, values, strict=True)
        }
        commits.append(LoggedCommit(sha, parents.partition(" ")[0], trailers))
    return commits


def merge_commits(project: Project, since: str, tip: str) -> list[str]:
    """Return the merges on the first-parent line after `since`, oldest first."""
    args = ("rev-list", "--reverse", "--first-parent", "--min-parents=2")
    listed = _git(project, *args, f"{since}..{tip}", "--", isolated=True)
    return listed.stdout.splitlines()


def commit_subject(project: Project, commit: str) -> str:
    """Return the subject line of a commit."""
    return _git(
        project,
        "log",
        "-1",
        "--no-show-signature",
        "--encoding=UTF-8",
        "--format=%s",
        commit,
        "--",
        isolated=True,
    ).stdout.strip()


def tree_paths(project: Project, tree: str) -> set[str]:
    """Return the path of every file and link of `tree`."""
    return set(_tree_entries(project, tree))


def _tree_entries(project: Project, tree: str) -> dict[str, _Entry]:
    """Return every entry of `tree` as {path: entry}."""
    listed = _git(
        project, "ls-tree", "-r", "-z", tree, exact=True, isolated=True
    ).stdout
    entries = {}
    for line in filter(None, listed.split("\0")):
        meta, path = line.split("\t", 1)
        mode, _kind, sha = meta.split()
        entries[path] = _Entry(mode, sha)
    return entries


class Restored(NamedTuple):
    """How many paths `restore_paths` put back, and the ones it kept."""

    restored: int
    kept: list[str]


def restore_paths(project: Project, from_tree: str, to_tree: str) -> Restored:
    """Put the paths that differ between two trees back to their ``from_tree`` state.

    Only the ``from_tree``-to-``to_tree`` diff is touched, both sides of a rename,
    so edits to any other path stay. A path is kept, with the other side of its
    rename, when its working tree matches neither tree, when writing it would
    remove something outside the diff, or when it was a link that points out of the
    project or could once another link is back. A path already in its ``from_tree``
    state counts as put back, so a restore whose commit failed can run again. The
    stored bytes are written as they are, and a path absent from ``from_tree`` is
    unlinked unless a folder above it is no longer one.
    """
    groups: list[set[str]] = []
    for change in diff_summary(project, from_tree, to_tree):
        group = {change.path}
        if change.old_path is not None:
            group.add(change.old_path)
        groups.append(group)
    if not groups:
        return Restored(0, [])
    changed = set().union(*groups)
    entries = {
        path: entry
        for path, entry in _tree_entries(project, from_tree).items()
        if path in changed
    }
    refused = _changed_since(project, to_tree, changed)
    if refused:
        refused &= _changed_since(project, from_tree, refused)
    refused |= {
        path
        for path, entry in entries.items()
        if entry.mode == "120000"
        and _may_lead_outside(
            project_dir(project), path, os.fsdecode(_blob_bytes(project, entry.sha))
        )
    }

    def keep() -> set[str]:
        return {p for group in groups if group & refused for p in group}

    root = project_dir(project)
    # A path kept here is no longer removed, which can put it in another's way.
    while True:
        removed = changed - keep() - entries.keys()
        blocked = {
            path
            for path, entry in entries.items()
            if _in_the_way(root, path, entry.mode, removed)
        }
        if blocked <= refused:
            break
        refused |= blocked
    kept = keep()
    paths = changed - kept
    try:
        # Removals first, as a turn may have swapped a file and a folder.
        for path in sorted(paths - entries.keys()):
            _remove_file(root, path)
        for path in sorted(paths & entries.keys()):
            _write_entry(project, path, entries[path])
    except OSError as exc:
        msg = "A file of the project could not be restored"
        raise UnprocessableError(msg) from exc
    return Restored(len(paths), sorted(kept))


def _in_the_way(root: Path, path: str, mode: str, removed: set[str]) -> bool:
    """Whether writing `path` would lose something that `removed` does not name."""
    for parent in PurePosixPath(path).parents:
        folder = root / parent
        if str(parent) in removed or str(parent) == ".":
            continue
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            return True
    target = root / path
    if mode == "160000" or target.is_symlink() or not target.is_dir():
        return False
    for folder, subfolders, files in os.walk(target):
        links = [name for name in subfolders if (Path(folder) / name).is_symlink()]
        for name in files + links:
            if (Path(folder) / name).relative_to(root).as_posix() not in removed:
                return True
    return False


def _remove_file(root: Path, path: str) -> None:
    """Unlink the file or link at `path`, leaving a folder there alone."""
    try:
        with open_parent(root, path) as (folder, name):
            mode = os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode
            if not stat.S_ISDIR(mode):
                os.unlink(name, dir_fd=folder)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise


def _write_entry(project: Project, path: str, entry: _Entry) -> None:
    """Put one tree entry on disk, replacing the file or link there in one step."""
    root = project_dir(project)
    target = root / path
    if entry.mode == "160000":
        _remove_file(root, path)
        with (
            open_parent(root, path, create=True) as (folder, name),
            contextlib.suppress(FileExistsError),
        ):
            os.mkdir(name, dir_fd=folder)
        return
    # Only empty folders are left where a file was swapped for a folder.
    if target.is_dir() and not target.is_symlink():
        for folder_path, _, _ in os.walk(target, topdown=False):
            Path(folder_path).rmdir()
    with open_parent(root, path, create=True) as (folder, name):
        temp = f".script-restore-{uuid.uuid4().hex}"
        try:
            if entry.mode == "120000":
                link = os.fsdecode(_blob_bytes(project, entry.sha))
                os.symlink(link, temp, dir_fd=folder)
            else:
                permissions = 0o777 if entry.mode == "100755" else 0o666
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                fd = os.open(temp, flags, permissions, dir_fd=folder)
                # Straight from git, as a file may be larger than the memory.
                with os.fdopen(fd, "wb") as file:
                    _git(
                        project,
                        "cat-file",
                        "blob",
                        entry.sha,
                        stdout=file,
                        isolated=True,
                    )
            os.rename(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=folder)


def _blob_bytes(project: Project, sha: str) -> bytes:
    """Return the stored bytes of a blob, for a small one such as a link target."""
    result = _git(project, "cat-file", "blob", sha, exact=True, isolated=True)
    return os.fsencode(result.stdout)


def _changed_since(project: Project, tree: str, paths: set[str]) -> set[str]:
    """Return the paths whose working tree no longer matches ``tree``."""
    # Seeded from `tree`, its files count as tracked whatever HEAD says.
    now = snapshot_tree(project, tree)
    changed = changed_paths(project, tree, now) & paths
    # An ignore rule hides a file written where `tree` has none.
    present = _tree_entries(project, tree)
    root = project_dir(project)
    return changed | {p for p in paths if p not in present and _holds_file(root, p)}


def _holds_file(root: Path, path: str) -> bool:
    """Whether a file or link is at `path`, reached through real folders."""
    try:
        with open_parent(root, path) as (folder, name):
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return False
    # An upload may be a link into the content store.
    return stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)


def show_file(project: Project, committish: str, path: str) -> str | None:
    """File content at a commit or tree, or None when the path is absent.

    A file of more than 16 MiB raises `OutputLimitError`.
    """
    result = _git(
        project,
        "show",
        f"{committish}:{path}",
        check=False,
        max_output=_MAX_SHOWN_BYTES,
    )
    if result.returncode != 0:
        return None
    return result.stdout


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


def git_path(path: Path, name: str) -> Path:
    """Return where the repository at `path` keeps its file `name`.

    A linked worktree keeps shared files in the common git dir.
    """
    found = run_git(["--git-dir=.git", "rev-parse", "--git-path", name], cwd=path)
    return path / found.stdout.removesuffix("\n")


def checkout_commit(
    path: Path, ref: str | None = None, *, follow_gitfile: bool = False
) -> str | None:
    """HEAD commit SHA of the checkout at a path, None without a repository or commit.

    A `ref` that exists is read in HEAD's place. A parent repository never counts.
    Raises `UnprocessableError` for a `.git` that is there but cannot be read.
    A `.git` file is followed with `follow_gitfile` alone.
    """
    try:
        return head_commit(path, ref, follow_gitfile=follow_gitfile)
    except GitError as exc:
        msg = "The project's git state could not be read"
        raise UnprocessableError(msg) from exc


def origin_url(path: Path) -> str | None:
    """Fetch URL of `origin` in a repo at a path, or None when there is none."""
    args = ["--git-dir=.git", "remote", "get-url", "origin"]
    result = run_git(args, cwd=path, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def clone_worktree(src: Path, dest: Path, ref: str | None) -> None:
    """Give `dest` a repository of its own for the linked worktree `src`.

    No file is checked out. `ref` comes along if `src` has it, and so do the
    exclude lines, the sparse checkout and the URL of `origin`. `src` is only read.
    Git may use the file protocol alone, so nothing goes over the network.
    """
    local = {"GIT_ALLOW_PROTOCOL": "file"}

    def source(*args: str, check: bool = True) -> CommandResult:
        return run_git(["--git-dir=.git", *args], cwd=src, check=check)

    def copy(*args: str) -> None:
        run_git(["--git-dir=.git", *args], cwd=dest, env=local)

    # Named, as the user's `clone.defaultRemoteName` would change it.
    clone = ["clone", "--origin=origin", "--no-local", "--no-checkout"]
    try:
        run_git([*clone, str(src), str(dest)], cwd=src, env=local)
        if ref and source("rev-parse", "--verify", "--quiet", ref, check=False).ok:
            copy("fetch", "--no-tags", str(src), f"+{ref}:{ref}")
    except UnprocessableError as exc:
        # Git's own words name host paths.
        msg = "The project's repository could not be cloned"
        if _lacks_partial_objects(src):
            msg = (
                "A worktree of a partial clone that lacks objects cannot be forked,"
                " fetch the missing objects first"
            )
        raise UnprocessableError(msg) from exc
    # The clone's `origin` is the source folder, which nothing may push to.
    copy("remote", "remove", "origin")
    if url := origin_url(src):
        copy("remote", "add", "origin", url)
    _copy_git_file(src, dest, "info/exclude")
    sparse = source("config", "--bool", "core.sparseCheckout", check=False)
    if sparse.stdout.strip() == "true":
        # The index holds which files the checkout left out.
        _copy_git_file(src, dest, "index")
        _copy_git_file(src, dest, "info/sparse-checkout")
        copy("config", "core.sparseCheckout", "true")


def _lacks_partial_objects(path: Path) -> bool:
    """Return True for a partial clone at `path` that is missing objects."""
    promisor = run_git(
        ["--git-dir=.git", "config", "--get-regexp", r"^remote\..*\.promisor$"],
        cwd=path,
        check=False,
    )
    if not promisor.stdout:
        return False
    # A large repository's object list is more than the memory should hold.
    with tempfile.TemporaryFile() as listed:
        # Lists a missing object as `?<sha>` and fetches none.
        run_git(
            ["--git-dir=.git", "rev-list", "--objects", "--all", "--missing=print"],
            cwd=path,
            check=False,
            stdout=listed,
        )
        listed.seek(0)
        return any(line.startswith(b"?") for line in listed)


def _copy_git_file(src: Path, dest: Path, name: str) -> None:
    found = git_path(src, name)
    if found.is_file():
        target = dest / ".git" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(found, target)


def _git(  # noqa: PLR0913  # keyword-only options of one subprocess
    project: Project,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
    exact: bool = False,
    stdin: bytes | BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    isolated: bool = False,
    max_output: int = MAX_OUTPUT,
) -> CommandResult:
    """Run a git command in the project's checkout, raising on failure.

    The git dir is named, so no surrounding repository is ever found.
    """
    return run_git(
        # `isolated` names it itself.
        args if isolated else ("--git-dir=.git", *args),
        cwd=project_dir(project),
        env=env,
        check=check,
        exact=exact,
        stdin=stdin,
        stdout=stdout,
        isolated=isolated,
        max_output=max_output,
    )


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
