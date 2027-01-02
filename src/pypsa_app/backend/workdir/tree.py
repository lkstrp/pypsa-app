"""The visible workdir: listing, resolution and writes under the containment guard."""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import uuid
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, NamedTuple

from boundedyaml import YamlBudgetError, read_bounded
from pypsa_app.backend.errors import (
    BlobGoneError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
from pypsa_app.backend.utils.validation import validate_path
from pypsa_app.backend.workdir.layout import (
    LAYOUT_FILE,
    LAYOUT_MAX_BYTES,
    WorkflowLayout,
    parse_layout,
)
from pypsa_app.backend.workdir.paths import (
    folder_present,
    local_store,
    not_ready_error,
    project_dir,
    store_dir,
)
from pypsa_app.backend.workdir.verified import open_verified
from runner.contentstore import is_digest
from runner.plugin.pypsa_app_snapshot import (
    guest_symlink_target,
    load_state,
    open_parent,
    read_guest_stat,
)
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from pypsa_app.backend.models import Project


class WorkdirEntry(NamedTuple):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


def read_workflow_layout(project: Project) -> WorkflowLayout | None:
    """Return the checkout's ``workdir-layout.yaml`` parsed.

    The result is None when it declares none, else `UnprocessableError` on a bad
    file.
    """
    if not os.path.lexists(project_dir(project) / LAYOUT_FILE):
        return None
    try:
        path = resolve_workdir_file(project, LAYOUT_FILE)
    except (NotFoundError, ForbiddenError) as e:
        msg = f"{LAYOUT_FILE} must be a regular file inside the workflow"
        raise UnprocessableError(msg) from e
    try:
        with open_verified(path) as handle:
            text = read_bounded(handle, LAYOUT_MAX_BYTES).decode()
    except YamlBudgetError as e:
        msg = f"{LAYOUT_FILE}: {e}"
        raise UnprocessableError(msg) from e
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as e:
        msg = f"{LAYOUT_FILE} is not valid UTF-8"
        raise UnprocessableError(msg) from e
    except OSError as e:
        msg = f"{LAYOUT_FILE} cannot be read"
        raise UnprocessableError(msg) from e
    return parse_layout(text)


def _is_link_root(target: Path) -> bool:
    """Whether `target` is under the content store.

    Under the tier's `objects/` only a well-formed blob counts, since a shard folder
    would list blobs of other projects.
    """
    if target.is_relative_to(_tier_objects()):
        return tier_blob_digest(target) is not None
    return target.is_relative_to(store_dir().resolve())


def _tier_objects() -> Path:
    return (Path(tier_root(str(store_dir()))) / "objects").resolve()


def tier_blob_digest(target: Path) -> str | None:
    """Return the digest of `target` when it is a blob path of the hub tier.

    A run can write there, so the name must be a digest in its own shard folder.
    """
    name = target.name
    if target.parent.parent != _tier_objects() or target.parent.name != name[:2]:
        return None
    return name if is_digest(name) else None


_tier_fetcher: Callable[[str, int | None], Path] | None = None


def register_tier_fetcher(fetch: Callable[[str, int | None], Path]) -> None:
    """Install the function that downloads a missing tier blob.

    It is set by the service layer, which this package may not import.
    """
    global _tier_fetcher  # noqa: PLW0603
    _tier_fetcher = fetch


def is_lazy_link(target: Path) -> bool:
    """Whether `target` is a blob of the hub tier that is not fetched yet."""
    return not target.exists() and tier_blob_digest(target) is not None


def store_file(leaf: Path, raw_target: str) -> Path | None:
    """Return the content store file the link at `leaf` names, fetched if needed.

    None for any other link. Raises `BlobGoneError` for a blob gone everywhere.
    """
    target = _resolve_guest_target(leaf, raw_target)
    if not _is_link_root(target):
        return None
    if not target.exists():
        _fetch_if_lazy(leaf, target)
    if is_lazy_link(target):
        msg = "A linked file could not be fetched from the store"
        raise UnavailableError(msg)
    return target if target.is_file() else None


def visible_stat(
    project: Project,
    rel_path: str,
    target: Path,
    walk_entries: Callable[[], dict[str, list[Any]]] | None = None,
) -> tuple[int, int]:
    """Return the (size, mtime_ns) of a resolved file.

    A lazy blob's comes from the walk state.

    `walk_entries` supplies the walk state's entries, so a caller resolving many
    files parses it once; without it each lazy blob reads it from disk. A cached entry
    whose digest differs from the blob's is replaced by one disk read.
    """
    try:
        st = target.stat()
    except FileNotFoundError:
        if not is_lazy_link(target):
            raise
        digest = tier_blob_digest(target)
        entry = walk_entries().get(rel_path) if walk_entries is not None else None
        if entry is None or entry[3] != digest:
            # A cached entry of an older blob would pair its size with the new one.
            entry = load_state(project_dir(project))[1].get(rel_path)
        if entry is None or entry[3] != digest:
            raise
        return entry[1], entry[2]
    return st.st_size, st.st_mtime_ns


def changed_after(project: Project, path: str, moment: datetime) -> bool:
    """Whether `path` changed after `moment`, naive UTC, by its folder once gone."""
    leaf = project_dir(project) / path
    while True:
        try:
            changed = leaf.lstat().st_mtime
        except (FileNotFoundError, NotADirectoryError):
            leaf = leaf.parent
        else:
            return changed > moment.replace(tzinfo=UTC).timestamp()


def _fetch_if_lazy(leaf: Path, target: Path) -> None:
    """Fetch a missing tier blob when a fetcher is installed.

    A blob gone from every source takes its dangling link with it, the one case
    that makes the file absent in the tree.
    """
    digest = tier_blob_digest(target)
    if digest is not None and _tier_fetcher is not None:
        try:
            _tier_fetcher(digest, None)
        except BlobGoneError:
            leaf.unlink(missing_ok=True)
            raise


def _resolve_guest_target(leaf: Path, raw_target: str) -> Path:
    """Resolve a pseudo-symlink's target text against its own dir. Pure path math."""
    target_path = Path(raw_target)
    joined = target_path if target_path.is_absolute() else leaf.parent / target_path
    return joined.resolve()


def _is_pseudo_symlink_terminus(path: Path) -> bool:
    """Return whether `path` is a plain existing file.

    So a pseudo-symlink resolves at most one hop.
    """
    if not path.is_file():
        return False
    return guest_symlink_target(path) is None


def _resolve_pseudo_symlink(
    root: Path, leaf: Path, raw_target: str, *, must_exist: bool
) -> Path:
    """Resolve a guest-written pseudo-symlink at leaf to its target.

    It is under the same containments as a real link.
    """
    target = _resolve_guest_target(leaf, raw_target)
    if _is_link_root(target):
        if must_exist and not _is_pseudo_symlink_terminus(target):
            msg = f"File not found: {leaf.name}"
            raise NotFoundError(msg)
        return target

    root_resolved = root.resolve()
    if target.is_relative_to(root_resolved):
        hidden = target.relative_to(root_resolved).parts
        if not any(part.startswith(".") for part in hidden) and (
            not must_exist or _is_pseudo_symlink_terminus(target)
        ):
            return target

    msg = f"File not found: {leaf.name}"
    raise NotFoundError(msg)


def resolve_visible(
    project: Project, rel_path: str, *, must_exist: bool, fetch: bool = True
) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    The sanctioned symlinks, a leaf into `store_dir()`,
    return their resolved target so a later symlink flip cannot retarget an open.
    Every other symlink is re-checked for dot segments.

    A link to a tier blob not fetched yet is downloaded first, since the caller reads
    the bytes. With `fetch=False` it counts as existing and returns the dangling
    target, for callers that need only existence, size, mtime or the digest.
    """
    root = project_dir(project)
    candidate = root / rel_path
    if rel_path in ("", "."):
        return validate_path(candidate, base_dir=root, must_exist=must_exist)

    parts = Path(rel_path).parts
    if any(part == ".." for part in parts):
        msg = "Access denied: Path outside allowed directory"
        raise ForbiddenError(msg)
    validate_path(candidate.parent, base_dir=root, must_exist=False)
    if any(part.startswith(".") for part in parts):
        msg = f"File not found: {candidate.name}"
        raise NotFoundError(msg)

    leaf = candidate.parent.resolve() / candidate.name
    target = leaf.resolve()
    if target != leaf:
        if _is_link_root(target):
            if must_exist and fetch and not target.exists():
                _fetch_if_lazy(leaf, target)
            if must_exist and not target.exists() and not is_lazy_link(target):
                msg = f"File not found: {leaf.name}"
                raise NotFoundError(msg)
            return target
        path = validate_path(target, base_dir=root, must_exist=must_exist)
    else:
        raw_target = guest_symlink_target(leaf)
        if raw_target is not None:
            return _resolve_pseudo_symlink(
                root, leaf, raw_target, must_exist=must_exist
            )
        # No second resolve, it would follow a store link a concurrent fetch placed.
        path = leaf
        if must_exist and not path.exists():
            msg = f"File not found: {path.name}"
            raise NotFoundError(msg)

    hidden = path.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in hidden):
        msg = f"File not found: {path.name}"
        raise NotFoundError(msg)
    return path


def _entry_size(root: Path, child: os.DirEntry[str]) -> int:
    """Return a listed file's apparent size.

    It follows a pseudo-symlink through the same containment.

    Returns `0` when containment refuses, so a listing is no metadata oracle.
    """
    leaf = Path(child.path)
    raw_target = guest_symlink_target(leaf)
    if raw_target is None:
        return child.stat().st_size
    try:
        target = _resolve_pseudo_symlink(root, leaf, raw_target, must_exist=True)
    except (NotFoundError, ForbiddenError, OSError):
        return 0
    try:
        return target.stat().st_size
    except OSError:
        return 0


def dangling_tier_link(leaf: Path) -> bool:
    """Whether `leaf` is a link to a blob of the hub tier that is not fetched yet."""
    return tier_blob_digest(leaf.resolve()) is not None


def list_workdir(project: Project, rel_path: str = "") -> list[WorkdirEntry]:
    """Return the direct children of one workdir directory, dirs first.

    Dot-prefixed names are hidden.

    Children are keyed on the request path, since a `directory()` cache hit resolves
    outside root.
    """
    root = project_dir(project)
    if rel_path == "" and not root.is_dir():
        return []
    target = resolve_visible(project, rel_path, must_exist=True, fetch=False)
    if not target.is_dir():
        msg = f"Not a directory: {target.name}"
        raise NotFoundError(msg)
    rel = Path(rel_path)
    entries = []
    state: dict[str, list[Any]] | None = None
    with os.scandir(target) as children:
        for child in children:
            if child.name.startswith("."):
                continue
            path = (rel / child.name).as_posix()
            try:
                if child.is_dir():
                    entries.append(WorkdirEntry(child.name, path, "dir", None))
                elif child.is_file():
                    entries.append(
                        WorkdirEntry(child.name, path, "file", _entry_size(root, child))
                    )
                elif child.is_symlink() and dangling_tier_link(Path(child.path)):
                    if state is None:
                        state = load_state(root)[1]
                    entry = state.get(path)
                    size = entry[1] if entry else None
                    entries.append(WorkdirEntry(child.name, path, "file", size))
            except OSError:
                # A live run can remove an entry between the scandir and the stat.
                continue
    entries.sort(key=lambda entry: (entry.kind != "dir", entry.name.lower()))
    return entries


def walk_visible(
    project: Project, rel_dir: str, *, fetch: bool = True
) -> list[tuple[str, Path]]:
    """Return the visible files beneath a workdir directory.

    Each is a (path relative to it, target) pair.

    A lazy tier blob is downloaded, for the archive that reads it; with `fetch=False`
    it is kept as its dangling target.

    Follows the sanctioned links into the cache and the store, skips dot segments and
    anything containment refuses, and visits each real directory once.
    """
    out: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def walk(rel: str) -> None:
        try:
            real = resolve_visible(project, rel, must_exist=True, fetch=False)
        except (NotFoundError, ForbiddenError, FileNotFoundError):
            return
        if real in seen:
            return
        seen.add(real)
        try:
            children = list_workdir(project, rel)
        except (NotFoundError, ForbiddenError, FileNotFoundError):
            return
        for child in children:
            if child.kind == "dir":
                walk(child.path)
                continue
            try:
                target = resolve_visible(
                    project, child.path, must_exist=True, fetch=fetch
                )
            except (BlobGoneError, UnavailableError):
                raise
            except (NotFoundError, ForbiddenError, FileNotFoundError):
                continue
            if target.is_file() or is_lazy_link(target):
                out.append(
                    (Path(child.path).relative_to(rel_dir or ".").as_posix(), target)
                )

    walk(rel_dir)
    return out


def resolve_workdir_file(
    project: Project, rel_path: str, *, fetch: bool = True
) -> Path:
    """Resolve a key to an existing file inside the workdir.

    A lazy blob is fetched unless `fetch` is False.
    """
    return resolve_visible(project, rel_path, must_exist=True, fetch=fetch)


def open_workdir_file(project: Project, rel_path: str) -> BinaryIO:
    """Open an existing visible workdir file for reading, refusing a swapped-in link."""
    return open_verified(resolve_visible(project, rel_path, must_exist=True))


def write_workdir_file(
    project: Project,
    rel_path: str,
    chunks: Iterable[bytes],
    max_bytes: int,
    *,
    tiered: bool = False,
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, or with `tiered` into the local tier.

    An existing symlink or hardlinked key is replaced, so a write never goes through
    it into the cache or into a sibling sharing its inode.
    """
    root = project_dir(project)
    if "\x00" in rel_path:
        msg = "Path must not contain a NUL character"
        raise UnprocessableError(msg)
    # Key first, so an escape is refused as one whether or not a checkout exists.
    resolve_visible(project, rel_path, must_exist=False)
    if not folder_present(project):
        raise not_ready_error(project)
    # After the readiness guard, since `pathconf` needs the root to exist.
    _check_writable_key(root, rel_path)
    rel = Path(rel_path)
    path = root.resolve() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    guest_stat = read_guest_stat(path)
    is_pseudo_symlink = guest_stat is not None and stat.S_ISLNK(guest_stat.mode)
    if tiered:
        size = _write_into_tier(path, chunks, max_bytes)
        return WorkdirEntry(path.name, rel.as_posix(), "file", size)
    shared = _is_shared_inode(path)
    mode = stat.S_IMODE(path.lstat().st_mode) if shared else None
    if path.is_symlink() or is_pseudo_symlink or shared:
        path.unlink()
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
        if mode is not None:
            path.chmod(mode)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(path.name, rel.as_posix(), "file", size)


def write_app_text(project: Project, path: str, text: str) -> None:
    """Write `text` as UTF-8 to a path the app owns, following no symlink.

    Raises `OSError` with an errno in `NOT_THERE` when a folder of it is no folder.
    """
    with open_parent(project_dir(project), path, create=True) as (folder, name):
        # `EXCLUDE_LINES` keeps a file a crash left out of commits.
        temp = f".script-app-{uuid.uuid4().hex}"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(text.encode())
            os.rename(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=folder)
            raise


def remove_app_folder(project: Project, path: str) -> None:
    """Remove a folder the app wrote and what it holds, following no symlink."""
    with (
        contextlib.suppress(FileNotFoundError),
        open_parent(project_dir(project), path) as (folder, name),
    ):
        shutil.rmtree(name, dir_fd=folder)


# Leaves room for the `.{name}.{uuid}.lnk` temp link that `_write_into_tier` and
# the runner's storage plugin create next to the key, within the 255-byte name limit.
_TEMP_LINK_EXTRA_BYTES = len("." + "." + "0" * 32 + ".lnk")
_MAX_NAME_BYTES = 255 - _TEMP_LINK_EXTRA_BYTES


def _check_writable_key(root: Path, rel_path: str) -> None:
    """Refuse a key that names no file or one the filesystem cannot create."""
    rel = Path(rel_path)
    if rel == Path():
        msg = "Path must name a file"
        raise UnprocessableError(msg)
    if any(len(part.encode()) > _MAX_NAME_BYTES for part in rel.parts):
        msg = f"Each path segment must be at most {_MAX_NAME_BYTES} bytes"
        raise UnprocessableError(msg)
    path = root.resolve() / rel
    # PATH_MAX counts the trailing NUL; the temp link's name outgrows the key's.
    if len(os.fsencode(path)) + _TEMP_LINK_EXTRA_BYTES >= os.pathconf(
        root, "PC_PATH_MAX"
    ):
        msg = "Path is too long"
        raise UnprocessableError(msg)
    if path.is_dir() and not path.is_symlink():
        msg = f"{rel.as_posix()} is a directory"
        raise ConflictError(msg)


def _is_shared_inode(path: Path) -> bool:
    """Whether an in-place write to `path` would rewrite other hardlinks."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink > 1


def _write_into_tier(path: Path, chunks: Iterable[bytes], max_bytes: int) -> int:
    """Stream into the local tier and point `path` at the object."""
    tier = local_store()
    scratch = tier.tmp_dir()
    scratch.mkdir(parents=True, exist_ok=True)
    staged = scratch / f"upload-{uuid.uuid4().hex}"
    try:
        size = stream_to_file_with_limit(chunks, staged, max_bytes)
        digest = tier.put(staged, move=True, expect=None)
    finally:
        staged.unlink(missing_ok=True)
    link = path.with_name(f".{path.name}.{uuid.uuid4().hex}.lnk")
    link.symlink_to(tier.local_path(digest).resolve())
    try:
        link.replace(path)
    except OSError:
        link.unlink(missing_ok=True)
        raise
    return size
