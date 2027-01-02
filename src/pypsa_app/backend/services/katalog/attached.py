"""The Katalog runs a project holds, read from its `katalog/` folder.

A guest can write there, so an entry is read with a size cap, without aliases and
through no link but one into the content store.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import DomainError, UnavailableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.katalog import KatalogRun
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.katalog.index import read_index
from pypsa_app.backend.services.store.digest import content_digest
from pypsa_app.backend.workdir.paths import KATALOG_DIR, project_dir
from pypsa_app.backend.workdir.tree import store_file, tier_blob_digest

if TYPE_CHECKING:
    from collections.abc import Collection

    from pypsa_app.backend.schemas.katalog import NamedObject
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.katalog.index import IndexView

logger = logging.getLogger(__name__)

ENTRY_FILE = "entry.yaml"
_MAX_ENTRY_BYTES = 1024 * 1024
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]*")


class Standing(StrEnum):
    """How an attached version relates to the index."""

    CURRENT = "current"
    EDITED = "edited"
    OUTDATED = "outdated"
    WITHDRAWN = "withdrawn"
    UNLISTED = "unlisted"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AttachedRun:
    """An attached run: the entry beside its files and the files present."""

    run: KatalogRun
    files: list[str]


def run_dir(run_id: str) -> str:
    """Return the project path of an attached run."""
    return f"{KATALOG_DIR}/{run_id}"


def resolved_folders(path: Path) -> Path:
    """Return `path` with its folders resolved and its last entry as it is."""
    return path.parent.resolve() / path.name


def object_digest(path: Path, sizes: Collection[int]) -> str | None:
    """Return the digest of the store object at `path`, a link or a copy of it.

    Only a file of one of `sizes` is hashed, and `path` must have its folders
    resolved already.
    """
    try:
        if path.is_symlink():
            return tier_blob_digest(Path(os.path.realpath(path)))
        st = path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size in sizes:
            return content_digest(path)[1]
    except OSError:
        return None
    return None


def holds(path: Path, obj: NamedObject) -> bool:
    """Whether `path` is the store object `obj`, as `object_digest` reads it."""
    return object_digest(path, (obj.size,)) == obj.sha256


class _Loader(yaml.SafeLoader):
    """Refuses what makes a small file expensive: aliases and base-60 integers."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            msg = "an alias"
            raise yaml.YAMLError(msg)
        node = super().compose_node(parent, index)
        if (
            isinstance(node, yaml.ScalarNode)
            and node.tag == "tag:yaml.org,2002:int"
            and ":" in node.value
        ):
            # Built in quadratic time, and never written by an attach.
            msg = "a base-60 number"
            raise yaml.YAMLError(msg)
        return node


def _read(workdir: Path, leaf: Path) -> bytes:
    path = resolved_folders(leaf)
    if not path.is_relative_to(workdir.resolve()):
        msg = "outside the project"
        raise ValueError(msg)
    # A workdir rebuilt from a snapshot links the entry into the store.
    if path.is_symlink():
        target = store_file(path, str(path.readlink()))
        if target is None:
            msg = "a link"
            raise ValueError(msg)
        path = target
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            msg = "not a file"
            raise ValueError(msg)
        data = handle.read(_MAX_ENTRY_BYTES + 1)
    if len(data) > _MAX_ENTRY_BYTES:
        msg = f"over {_MAX_ENTRY_BYTES} bytes"
        raise ValueError(msg)
    return data


def attached_entry(workdir: Path, run_id: str) -> KatalogRun | None:
    """Return the entry of the attached run `run_id`, None without a readable one.

    Raises `UnavailableError` when the entry cannot be fetched from the store now.
    """
    if not _RUN_ID.fullmatch(run_id):
        return None
    leaf = workdir / run_dir(run_id) / ENTRY_FILE
    if not os.path.lexists(leaf):
        return None
    try:
        data = yaml.load(_read(workdir, leaf), Loader=_Loader)  # noqa: S506
        run = KatalogRun.model_validate(data)
        if run.id != run_id:
            msg = f"the entry names {run.id}"
            raise ValueError(msg)  # noqa: TRY301  # logged below
    except UnavailableError as exc:
        msg = f"The entry of {run_id} could not be fetched from the store, try again"
        raise UnavailableError(msg) from exc
    except (
        OSError,
        ValueError,
        ArithmeticError,
        TypeError,
        LookupError,
        AttributeError,
        RecursionError,
        yaml.YAMLError,
        DomainError,
    ):
        logger.warning(
            "Attached run has an unreadable entry",
            extra={"katalog_run": run_id},
            exc_info=True,
        )
        return None
    return run


def attached_run(workdir: Path, run_id: str) -> AttachedRun | None:
    """Return the attached run `run_id` and its files, as `attached_entry` reads it."""
    run = attached_entry(workdir, run_id)
    if run is None:
        return None
    folder = workdir / run_dir(run_id)
    root = workdir.resolve()
    present = [
        file.path
        for file in run.files
        if (path := resolved_folders(folder / file.path)).is_relative_to(root)
        and holds(path, file)
    ]
    return AttachedRun(run, present)


def attached_runs(workdir: Path) -> list[AttachedRun]:
    """Return every attached run of the project, by run id."""
    try:
        names = sorted(os.listdir(workdir / KATALOG_DIR))  # noqa: PTH208
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [run for name in names if (run := attached_run(workdir, name)) is not None]


def list_runs(access: Access) -> tuple[IndexView, list[AttachedRun]]:
    """Return the index as it can be read now and the runs the project holds."""
    require(access, ProjectRole.VIEWER)
    return read_index(), attached_runs(project_dir(access.project))


def standing(attached: AttachedRun, view: IndexView) -> tuple[Standing, str | None]:
    """Return how the attached version stands, and why when it is not current."""
    run = attached.run
    if view.index is None:
        return Standing.UNKNOWN, view.note
    current = view.index.run(run.id)
    if current is not None and current.version == run.version:
        if current.config != run.config:
            reason = (
                "its config is not the one the Katalog lists, attach the run again to "
                "restore it"
            )
            return Standing.EDITED, reason
        return Standing.CURRENT, None
    retired = view.index.retired_version(run.id, run.version)
    if retired is None:
        reason = f"the Katalog does not list version {run.version} of {run.id}"
        return Standing.UNLISTED, reason
    if current is None:
        # The run left the Katalog, whatever retired this version before.
        rows = (r for r in view.index.retired if r.id == run.id)
        retired = max(rows, key=lambda r: r.version)
    if retired.state == "withdrawn":
        return Standing.WITHDRAWN, retired.reason
    return Standing.OUTDATED, retired.reason
