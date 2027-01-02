"""Records and the sources they convert from, as the workdir holds them."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.workdir.paths import (
    UPLOADS_DIR,
    app_dir,
    exclude_app_dir,
    is_checkout,
    project_dir,
)
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    is_record_dir,
    read_stamp,
    record_version,
)
from pypsa_app.backend.workdir.tree import (
    dangling_tier_link,
    is_lazy_link,
    resolve_visible,
    tier_blob_digest,
    visible_stat,
)
from runner.plugin.pypsa_app_snapshot import load_state

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScannedRecord:
    """A record directory found in the workdir, with its stamp if the app wrote one."""

    path: str
    stamp: ConversionStamp | None
    version: str


@dataclass(frozen=True)
class ScannedSource:
    """A network-suffixed file, its stat when seen and the record it converts to."""

    path: str
    size: int
    mtime_ns: int
    record: str
    # Set for a link into the disk store, fetched or not.
    digest: str | None = None
    # When the file landed at its path. A fetched blob's own mtime says nothing of it.
    link_mtime_ns: int | None = None

    @property
    def written_ns(self) -> int:
        """The time to compare with a run's, `mtime_ns` but for a store link."""
        return self.mtime_ns if self.link_mtime_ns is None else self.link_mtime_ns


@dataclass(frozen=True)
class NetworkScan:
    """Every record in one workdir by path, and every candidate source by rank.

    Sources are in `SUPPORTED_SOURCE_SUFFIXES` order, then path.
    """

    records: list[ScannedRecord]
    sources: list[ScannedSource]


_STAGING_DIR = "staging"


def record_rel_for(source_rel: str) -> str:
    """Return the record path a source file converts to.

    Its suffix is swapped for `.record`.
    """
    return PurePosixPath(source_rel).with_suffix(RECORD_SUFFIX).as_posix()


def converts_to(source_rel: str, record_rel: str) -> bool:
    """Whether the record at `record_rel` is the one `source_rel` converts to.

    A copied record still names the original's source, which is not its own.
    """
    # A stamp is guest-written, and a path without a name has no suffix to swap.
    return bool(PurePosixPath(source_rel).name) and (
        record_rel_for(source_rel) == PurePosixPath(record_rel).as_posix()
    )


def _is_candidate(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES and (
        path.is_file() or dangling_tier_link(path)
    )


def _scan_dir(
    directory: Path, prefix: str, scan: tuple[list[ScannedRecord], list[str]]
) -> None:
    records, candidates = scan
    try:
        with os.scandir(directory) as entries:
            children = list(entries)
    except OSError:
        return
    for child in children:
        if child.name.startswith("."):
            continue
        rel = f"{prefix}{child.name}"
        try:
            if child.is_dir(follow_symlinks=False):
                path = Path(child.path)
                if is_record_dir(path):
                    records.append(
                        ScannedRecord(rel, read_stamp(path), record_version(path))
                    )
                else:
                    _scan_dir(path, f"{rel}/", scan)
            elif _is_candidate(Path(child.path)):
                candidates.append(rel)
        except OSError:
            # A live run can remove an entry between the scandir and the stat.
            continue


def _source_stat(project: Project, rel: str, target: Path) -> tuple[int, int]:
    """`visible_stat`, falling back to the walk row of a lazy link ahead of it.

    The materializer places a new link before saving its walk row. Dropping that
    path from the scan would read it as removed and sweep its verdict and record.
    """
    try:
        return visible_stat(project, rel, target)
    except FileNotFoundError:
        if not is_lazy_link(target):
            raise
        entry = load_state(project_dir(project))[1].get(rel)
        if entry is None:
            raise
        return entry[1], entry[2]


def _scanned_source(project: Project, rel: str) -> ScannedSource | None:
    try:
        target = resolve_visible(project, rel, must_exist=True, fetch=False)
        size, mtime_ns = _source_stat(project, rel, target)
        digest = tier_blob_digest(target)
        link_mtime_ns = (
            (project_dir(project) / rel).lstat().st_mtime_ns if digest else None
        )
    except (NotFoundError, ForbiddenError, OSError):
        return None
    return ScannedSource(
        rel, size, mtime_ns, record_rel_for(rel), digest, link_mtime_ns
    )


def source_at(project: Project, rel: str) -> ScannedSource | None:
    """Return the source at project path `rel` as `scan_networks` would, or None.

    `rel` may come from a stamp, which a guest can write.
    """
    try:
        if not _is_candidate(project_dir(project) / rel):
            return None
    except (OSError, ValueError):
        return None
    return _scanned_source(project, rel)


def source_beside(
    project: Project, record_rel: str, stamp: ConversionStamp
) -> ScannedSource | None:
    """Return the source that converts to `record_rel`, or None.

    A copied record's stamp names the original's source, so only its suffix counts.
    """
    suffixes = [*SUPPORTED_SOURCE_SUFFIXES]
    if stamp.source_path:
        suffixes.insert(0, PurePosixPath(stamp.source_path).suffix)
    for suffix in suffixes:
        rel = PurePosixPath(record_rel).with_suffix(suffix).as_posix()
        if (source := source_at(project, rel)) is not None:
            return source
    return None


def scan_networks(project: Project) -> NetworkScan:
    """Walk the workdir for records and for files that could convert into one.

    A file symlink counts only when `resolve_visible` lets it through.
    """
    root = project_dir(project)
    records: list[ScannedRecord] = []
    candidates: list[str] = []
    if root.is_dir():
        _scan_dir(root, "", (records, candidates))
    sources = sorted(
        (
            source
            for rel in candidates
            if (source := _scanned_source(project, rel)) is not None
        ),
        key=lambda source: (
            SUPPORTED_SOURCE_SUFFIXES.index(Path(source.path).suffix.lower()),
            source.path,
        ),
    )
    records.sort(key=lambda record: record.path)
    return NetworkScan(records, sources)


def network_record_dir(project: Project, rel: str) -> Path:
    """Return the record directory at project path `rel`, or `NotFoundError`."""
    try:
        path = resolve_visible(project, rel, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError, OSError) as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    if not path.is_dir() or not is_record_dir(path):
        msg = "Network not found"
        raise NotFoundError(msg)
    return path


def delete_network_record(project: Project, rel: str) -> None:
    """Remove the record directory at project path `rel`, or `NotFoundError`.

    Renamed aside first, so of two concurrent deletes one reads 404 instead of failing
    mid-rmtree.
    """
    record = network_record_dir(project, rel)
    aside = record.with_name(f".{record.name}.deleting-{uuid.uuid4().hex}")
    try:
        record.rename(aside)
    except FileNotFoundError as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    shutil.rmtree(aside)


def conversion_staging_root(project: Project) -> Path:
    """Where a conversion builds its record before publishing it. Pure path math."""
    return app_dir(project) / _STAGING_DIR


def record_dest(project: Project, source_rel: str) -> Path:
    """Where the record for source `source_rel` is published. Pure path math."""
    return resolve_visible(project, record_rel_for(source_rel), must_exist=False)


def source_present(project: Project, source_rel: str) -> bool:
    """Whether the source file a stamp names is still on disk inside the project.

    The stamp is guest-written, so a path the project does not show is not present.
    A link into the store not fetched yet counts, any other broken link does not.
    """
    rel = PurePosixPath(source_rel)
    if rel.is_absolute() or any(part.startswith(".") for part in rel.parts):
        return False
    try:
        parent = resolve_visible(
            project, rel.parent.as_posix(), must_exist=False, fetch=False
        )
        # A folder link into the store passes `resolve_visible`, the project ends here.
        if not parent.is_relative_to(project_dir(project).resolve()):
            return False
        if not rel.name:
            return False
        resolve_visible(project, source_rel, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError, OSError, ValueError):
        return False
    return True


def discard_record(project: Project, source_rel: str) -> None:
    """Remove the record converted from `source_rel`, if there is one."""
    shutil.rmtree(record_dest(project, source_rel), ignore_errors=True)


def discard_orphan_record(project: Project, record_rel: str) -> None:
    """Remove the record at `record_rel` as a delete does.

    It is kept if its source has reappeared.
    """
    try:
        stamp = read_stamp(network_record_dir(project, record_rel))
        if (
            stamp is not None
            and stamp.source_path
            and source_present(project, stamp.source_path)
        ):
            return
        delete_network_record(project, record_rel)
    except NotFoundError:
        return
    except OSError:
        logger.warning(
            "Orphan record could not be removed",
            extra={"project_id": str(project.id), "record_path": record_rel},
            exc_info=True,
        )


def exclude_records(project: Project) -> None:
    """Keep converted records out of the checkout's git status, once it is one.

    Keyed on `is_checkout`, since an exclude written into a VM's empty `.git` would
    wedge the fill.
    """
    root = project_dir(project)
    registered = project.path is not None
    if is_checkout(root, follow_gitfile=registered):
        exclude_app_dir(root, best_effort=True, follow_gitfile=registered)


def upload_listing_rel(filename: str) -> str:
    """Return the workdir path a file named `filename` has in the uploads folder."""
    return f"{UPLOADS_DIR}/{filename}"
