"""The Katalog's entry and index: a run as reviewed in `katalog/` and as published.

Readers ignore unknown keys, so an older install reads an index with a later
additive field. `parse_source_entry` alone is strict.
"""

import datetime as dt
import re
from collections.abc import Iterable
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import AfterValidator, BaseModel, Field, model_validator

from pypsa_app.backend.schemas.store import Digest

SCHEMA_VERSION = 1

_YEAR = re.compile(r"[0-9]{4}")


def _relative_path(path: str) -> str:
    if any(c in path for c in "\\\0") or any(
        part == "" or part.startswith(".") for part in path.split("/")
    ):
        msg = f"path {path!r} is not a plain relative POSIX path without hidden names"
        raise ValueError(msg)
    if path.lower().endswith(".h5"):
        msg = f"path {path!r} is an HDF5 file"
        raise ValueError(msg)
    return path


def _netcdf_path(path: str) -> str:
    if not path.endswith(".nc"):
        msg = f"path {path!r} is not a .nc file"
        raise ValueError(msg)
    return path


def _year_keys(value: Any) -> Any:
    """Return `value` with the year keys that JSON turned into strings as ints."""
    if isinstance(value, dict):
        return {
            int(k) if isinstance(k, str) and _YEAR.fullmatch(k) else k: _year_keys(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_year_keys(item) for item in value]
    return value


RunId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
RelativePath = Annotated[str, AfterValidator(_relative_path)]
NetworkPath = Annotated[RelativePath, AfterValidator(_netcdf_path)]
Size = Annotated[int, Field(ge=0)]
Version = Annotated[int, Field(ge=1)]


class NamedObject(BaseModel):
    sha256: Digest
    size: Size


class RecordFile(NamedObject):
    """One file of a record, relative to the record directory."""

    path: RelativePath


class RunRecord(BaseModel):
    """The converted record of a network."""

    path: RelativePath
    format: int
    files: list[RecordFile]


class RunFile(NamedObject):
    """One solved network, relative to the run."""

    path: NetworkPath
    horizon: int | None
    record: RunRecord | None = None


class SourceVersion(BaseModel):
    repository: str
    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class Estimate(BaseModel):
    cpu_hours: float | None = None
    wall_hours: float | None = None
    memory_gb: float | None = None


class KatalogRun(BaseModel):
    """One solved run."""

    id: RunId
    version: Version
    model: str
    title: str
    description: str
    contributor: str
    countries: int
    regions: int | None
    resolution: str
    sectors: list[str]
    foresight: str | None
    horizons: list[int]
    weather_year: int
    carbon: str | None
    provides: list[str]
    limitations: list[str]
    known_issues: list[str]
    source: SourceVersion
    solved: dt.date | None
    estimate: Estimate | None
    config: Annotated[dict[str, Any], AfterValidator(_year_keys)]
    files: list[RunFile] = []

    @model_validator(mode="after")
    def _files_fit_the_run(self) -> Self:
        _unique("file path", (f.path for f in self.files))
        for file in self.files:
            if file.horizon is not None and file.horizon not in self.horizons:
                msg = f"{file.path}: horizon {file.horizon} is not in horizons"
                raise ValueError(msg)
        _sizes(self.objects())
        return self

    def objects(self) -> list[NamedObject]:
        """Every object the run names: its networks and their record files."""
        records = [f.record for f in self.files if f.record is not None]
        return [*self.files, *(part for r in records for part in r.files)]


class RetiredRun(BaseModel):
    """A superseded or withdrawn version and the objects it named."""

    id: RunId
    version: Version
    model: str
    state: Literal["superseded", "withdrawn"]
    date: dt.date
    reason: str
    objects: list[NamedObject]


class KatalogIndex(BaseModel):
    schema_version: Literal[1]
    runs: list[KatalogRun]
    retired: list[RetiredRun]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _unique("run id", (r.id for r in self.runs))
        self.named()
        return self

    def run(self, run_id: str) -> KatalogRun | None:
        return next((r for r in self.runs if r.id == run_id), None)

    def retired_version(self, run_id: str, version: int) -> RetiredRun | None:
        return next(
            (r for r in self.retired if (r.id, r.version) == (run_id, version)), None
        )

    def named(self) -> dict[str, int]:
        """Size by digest of the objects of current and retired runs."""
        current = [o for r in self.runs for o in r.objects()]
        return _sizes([*current, *(o for r in self.retired for o in r.objects)])


def _unique(what: str, values: Iterable[str]) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            msg = f"{what} {value!r} repeats"
            raise ValueError(msg)
        seen.add(value)


def _sizes(objects: Iterable[NamedObject]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for obj in objects:
        if sizes.setdefault(obj.sha256, obj.size) != obj.size:
            msg = f"object {obj.sha256} is named with two sizes"
            raise ValueError(msg)
    return sizes


def parse_source_entry(text: str) -> KatalogRun:
    """Parse an entry of the repo's `katalog/` folder.

    Unknown keys are refused, and so are a `record`, which publishing adds, and a
    config the JSON index would change. Raises `ValueError`.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = f"not YAML: {exc}"
        raise ValueError(msg) from exc
    run = KatalogRun.model_validate(data, extra="forbid")
    if any(f.record is not None for f in run.files):
        msg = f"{run.id}: a record is added by publishing, not written in the entry"
        raise ValueError(msg)
    if KatalogRun.model_validate_json(run.model_dump_json()).config != run.config:
        msg = f"{run.id}: the config holds a value or key that JSON cannot keep"
        raise ValueError(msg)
    return run


def parse_index(data: bytes) -> KatalogIndex:
    """Parse a published index. Raises `ValueError`, also for another schema version."""
    return KatalogIndex.model_validate_json(data)
