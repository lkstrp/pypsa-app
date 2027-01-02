"""Publishing runs to the Katalog bucket.

Objects lie under `objects/<sha256>`, and `index.json` is written after them.
An object is deleted once the index no longer names it and it is `GRACE` old.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from knowledge import KnowledgeError
from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.katalog import (
    SCHEMA_VERSION,
    KatalogIndex,
    KatalogRun,
    NamedObject,
    RecordFile,
    RetiredRun,
    RunRecord,
    parse_index,
    parse_source_entry,
)
from pypsa_app.backend.workdir.conversion import convert_to_record
from pypsa_app.backend.workdir.networks import record_rel_for
from pypsa_app.backend.workflows.profile import get_profile, knowledge_for
from runner.plugin.pypsa_app_snapshot import hash_file

if TYPE_CHECKING:
    from datetime import datetime
    from typing import Literal

    from pypsa_app.backend.bucket.client import Bucket
    from pypsa_app.backend.schemas.katalog import RunFile

INDEX_KEY = "index.json"
OBJECTS = "objects/"
GRACE = timedelta(days=30)

_CACHE_CONTROL = "max-age=60"
# The first bytes of a classic NetCDF file, and of the HDF5 that NetCDF-4 uses.
_MAGIC = (b"CDF", b"\x89HDF\r\n\x1a\n")
_YEAR_SUFFIX = re.compile(r"_([0-9]{4})$")


@dataclass
class Plan:
    """What a call changes in the bucket."""

    uploads: list[NamedObject] = field(default_factory=list)
    retired: list[RetiredRun] = field(default_factory=list)
    deletions: list[str] = field(default_factory=list)
    index: KatalogIndex = field(
        default_factory=lambda: KatalogIndex(
            schema_version=SCHEMA_VERSION, runs=[], retired=[]
        )
    )


def publish_runs(
    bucket: Bucket,
    entries: list[Path],
    files: Path,
    *,
    reason: str | None,
    now: datetime,
    dry_run: bool,
) -> Plan:
    """Publish the runs of `entries`, their files read from `files/<run>/`.

    Everything is checked and converted before the first upload.
    """
    raw, index = _read_index(bucket)
    runs = [_parse_entry(entry) for entry in entries]
    if len({run.id for run in runs}) != len(runs):
        msg = "two entries name the same run"
        raise UnprocessableError(msg)
    stored = {o.key.removeprefix(OBJECTS): o.size for o in bucket.list_objects(OBJECTS)}

    plan = Plan()
    current = {run.id: run for run in index.runs}
    sources: dict[str, tuple[NamedObject, Path]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for run in runs:
            currency = _check_model(run)
            networks = _check_files(run, files / run.id)
            old = current.get(run.id)
            if old is not None and _same_entry(run, old):
                kept = {f.path: f.record for f in old.files}
            else:
                _check_version(run, old, index)
                kept = {}
                if old is not None:
                    why = _superseding_reason(old, reason)
                    plan.retired.append(_retire(old, "superseded", why, now))
            published = []
            for file, network in zip(run.files, networks, strict=True):
                sources[file.sha256] = (file, network)
                record = kept.get(file.path)
                if record is None or any(
                    stored.get(p.sha256) != p.size for p in record.files
                ):
                    record, parts = _convert(
                        run.id, file, network, Path(tmp) / run.id, currency
                    )
                    sources.update({p.sha256: (p, path) for p, path in parts})
                published.append(file.model_copy(update={"record": record}))
            current[run.id] = run.model_copy(update={"files": published})

        plan.uploads = [
            NamedObject(sha256=sha, size=obj.size)
            for sha, (obj, _) in sources.items()
            if stored.get(sha) != obj.size
        ]
        _finish_index(plan, current, index, now)
        if raw is None:
            _check_unused(set(stored), {*sources, *plan.index.named()})
        if not dry_run:
            if raw is None:
                # Marks the bucket as the Katalog's, as a rerun converts records to
                # other bytes than an interrupted first publish left behind.
                _check_unchanged(bucket, None)
                raw = Plan().index.model_dump_json().encode()
                bucket.put_bytes(INDEX_KEY, raw, cache_control=_CACHE_CONTROL)
            for upload in plan.uploads:
                bucket.upload_file(
                    OBJECTS + upload.sha256, sources[upload.sha256][1], upload.sha256
                )
    _commit(bucket, plan, raw, now=now, dry_run=dry_run)
    return plan


def withdraw_run(
    bucket: Bucket, run_id: str, *, reason: str, now: datetime, dry_run: bool
) -> Plan:
    """Take the run out of the Katalog, listed as withdrawn with `reason`."""
    if not reason.strip():
        msg = "withdrawing a run needs a reason"
        raise UnprocessableError(msg)
    raw, index = _read_index(bucket)
    current = {run.id: run for run in index.runs}
    run = current.pop(run_id, None)
    if run is None:
        msg = f"the Katalog has no run {run_id!r}"
        raise NotFoundError(msg)
    plan = Plan(retired=[_retire(run, "withdrawn", reason, now)])
    _finish_index(plan, current, index, now)
    _commit(bucket, plan, raw, now=now, dry_run=dry_run)
    return plan


def clean(bucket: Bucket, *, now: datetime, dry_run: bool) -> Plan:
    """Delete the objects nothing names any more."""
    raw, index = _read_index(bucket)
    plan = Plan()
    if raw is None:
        return plan
    _finish_index(plan, {run.id: run for run in index.runs}, index, now)
    _commit(bucket, plan, raw, now=now, dry_run=dry_run)
    return plan


def files_block(directory: Path) -> str:
    """Return the `files:` YAML block of the entry of the run in `directory`."""
    rows = []
    for path in sorted(directory.rglob("*.nc")):
        year = _YEAR_SUFFIX.search(path.stem)
        rows.append(
            {
                "path": path.relative_to(directory).as_posix(),
                "horizon": int(year[1]) if year else None,
                "size": path.stat().st_size,
                "sha256": hash_file(path),
            }
        )
    if not rows:
        msg = f"{directory.name} holds no .nc file"
        raise UnprocessableError(msg)
    return yaml.safe_dump({"files": rows}, sort_keys=False)


def _check_unused(stored: set[str], publishing: set[str]) -> None:
    """Refuse a bucket without an index that holds other objects."""
    if stored - publishing:
        msg = (
            "the bucket has no index.json but holds objects this publish does not "
            "name, check KATALOG_S3_BUCKET"
        )
        raise ConflictError(msg)


def _check_unchanged(bucket: Bucket, read: bytes | None) -> None:
    if bucket.get_bytes(INDEX_KEY) != read:
        msg = "the index changed while publishing, run the command again"
        raise ConflictError(msg)


def _read_index(bucket: Bucket) -> tuple[bytes | None, KatalogIndex]:
    raw = bucket.get_bytes(INDEX_KEY)
    if raw is None:
        return None, Plan().index
    try:
        return raw, parse_index(raw)
    except ValueError as exc:
        msg = f"the published index is invalid: {exc}"
        raise ConflictError(msg) from exc


def _parse_entry(entry: Path) -> KatalogRun:
    try:
        return parse_source_entry(entry.read_text(encoding="utf-8"))
    except OSError as exc:
        msg = f"{entry.name} cannot be read: {exc.strerror}"
        raise UnprocessableError(msg) from exc
    except ValueError as exc:
        msg = f"{entry.name}: {exc}"
        raise UnprocessableError(msg) from exc


def _check_model(run: KatalogRun) -> str | None:
    """Check the run's model and quantities, return the model's currency."""
    profile = get_profile(run.model)
    if profile is None:
        msg = f"{run.id}: unknown model {run.model!r}"
        raise UnprocessableError(msg)
    knowledge = knowledge_for(run.model)
    for slug in run.provides:
        try:
            _, recipe = knowledge.quantity(slug)
        except KnowledgeError as exc:
            msg = f"{run.id}: {exc}"
            raise UnprocessableError(msg) from exc
        if recipe is None:
            msg = f"{run.id}: {run.model} has no recipe for {slug!r}"
            raise UnprocessableError(msg)
    return profile.currency


def _check_files(run: KatalogRun, directory: Path) -> list[Path]:
    """Check the run's files against the entry, return their paths."""
    if not run.files:
        msg = f"{run.id} has no files"
        raise UnprocessableError(msg)
    paths = []
    for file in run.files:
        name = f"{run.id}: {file.path}"
        path = directory / file.path
        if not path.is_file():
            msg = f"{name} is missing"
            raise UnprocessableError(msg)
        if path.stat().st_size != file.size:
            msg = f"{name} does not have the entry's size"
            raise UnprocessableError(msg)
        if hash_file(path) != file.sha256:
            msg = f"{name} does not have the entry's hash"
            raise UnprocessableError(msg)
        with path.open("rb") as handle:
            if not handle.read(8).startswith(_MAGIC):
                msg = f"{name} is not a NetCDF file"
                raise UnprocessableError(msg)
        paths.append(path)
    return paths


def _same_entry(run: KatalogRun, published: KatalogRun) -> bool:
    records = {"files": {"__all__": {"record"}}}
    return run.model_dump(mode="json", exclude=records) == published.model_dump(
        mode="json", exclude=records
    )


def _check_version(
    run: KatalogRun, old: KatalogRun | None, index: KatalogIndex
) -> None:
    """Refuse a changed or returning run whose version is not a higher one."""
    versions = [r.version for r in index.retired if r.id == run.id]
    if old is not None:
        versions.append(old.version)
    if versions and run.version <= max(versions):
        msg = f"{run.id} needs a higher version than {max(versions)}"
        raise ConflictError(msg)


def _superseding_reason(old: KatalogRun, reason: str | None) -> str:
    if reason is None or not reason.strip():
        msg = f"{old.id}: superseding version {old.version} needs a reason"
        raise UnprocessableError(msg)
    return reason


def _convert(
    run_id: str, file: RunFile, network: Path, scratch: Path, currency: str | None
) -> tuple[RunRecord, list[tuple[RecordFile, Path]]]:
    """Convert a network, return its record and each record file's path."""
    rel = record_rel_for(file.path)
    dest = scratch / rel
    stamp = convert_to_record(
        # The operator's folder may be linked, and the child opens through no link.
        network.parent.resolve() / network.name,
        dest,
        staging_root=scratch / ".staging",
        origin="converted",
        source_path=f"katalog/{run_id}/{file.path}",
        run_id=None,
        display_name=network.name,
        replace=False,
        currency=currency,
        source_sha256=file.sha256,
    )
    parts = [
        (
            RecordFile(
                path=path.relative_to(dest).as_posix(),
                sha256=hash_file(path),
                size=path.stat().st_size,
            ),
            path,
        )
        for path in sorted(dest.rglob("*"))
        if path.is_file()
    ]
    record = RunRecord(path=rel, format=stamp.format, files=[p for p, _ in parts])
    return record, parts


def _retire(
    run: KatalogRun,
    state: Literal["superseded", "withdrawn"],
    reason: str,
    now: datetime,
) -> RetiredRun:
    objects = {o.sha256: o.size for o in run.objects()}
    return RetiredRun(
        id=run.id,
        version=run.version,
        model=run.model,
        state=state,
        date=now.date(),
        reason=reason,
        objects=[NamedObject(sha256=sha, size=size) for sha, size in objects.items()],
    )


def _finish_index(
    plan: Plan, current: dict[str, KatalogRun], old: KatalogIndex, now: datetime
) -> None:
    """Set the plan's new index, emptying the rows retired over `GRACE` ago."""
    rows = [
        row.model_copy(update={"objects": []}) if now.date() - row.date > GRACE else row
        for row in [*old.retired, *plan.retired]
    ]
    plan.index = KatalogIndex(
        schema_version=SCHEMA_VERSION,
        runs=[current[run_id] for run_id in sorted(current)],
        retired=rows,
    )


def _commit(
    bucket: Bucket, plan: Plan, read: bytes | None, *, now: datetime, dry_run: bool
) -> None:
    """Write the new index, then delete what it lets go."""
    named = plan.index.named()
    plan.deletions = [
        o.key
        for o in bucket.list_objects(OBJECTS)
        if o.key.removeprefix(OBJECTS) not in named and now - o.last_modified > GRACE
    ]
    if dry_run:
        return
    _check_unchanged(bucket, read)
    data = plan.index.model_dump_json().encode()
    if data != read:
        bucket.put_bytes(INDEX_KEY, data, cache_control=_CACHE_CONTROL)
    bucket.delete_keys(plan.deletions)
