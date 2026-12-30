"""Request and response bodies of the shared store API."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StringConstraints,
    model_validator,
)

from pypsa_app.backend.schemas.limits import Name, PathText

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
# The PostgreSQL INTEGER maximum of StoreSnapshot.version.
MAX_VERSION = 2**31 - 1
MAX_SNAPSHOT_FILES = 100_000

LinkTarget = Annotated[str, Field(max_length=1024)]
# Permission bits only: setuid, setgid and sticky are dropped.
Mode = Annotated[int, AfterValidator(lambda mode: mode & 0o777)]


class StoreFile(BaseModel):
    """One blob of a pointer; ``path`` is empty for a single-file pointer."""

    path: PathText
    hash: Digest
    size: int = Field(ge=0)


class PointerWrite(BaseModel):
    files: list[StoreFile] = Field(min_length=1, max_length=MAX_SNAPSHOT_FILES)


class PointerResponse(BaseModel):
    files: list[StoreFile]
    created_at: datetime


class PointerWritten(BaseModel):
    written: bool


# S3's multipart part limit.
MAX_UPLOAD_PARTS = 10_000


class UploadRequest(BaseModel):
    hash: Digest
    size: int = Field(ge=0)
    # The project a session caller uploads for, a run token carries its own.
    project_id: uuid.UUID | None = None


class UploadPresent(BaseModel):
    state: Literal["present"] = "present"


class UploadSingle(BaseModel):
    state: Literal["single"] = "single"
    url: str


class UploadChunked(BaseModel):
    state: Literal["chunked"] = "chunked"
    part_size: int


class UploadParts(BaseModel):
    """The part hashes of a blob above the part size, in order."""

    hash: Digest
    size: int = Field(ge=0)
    parts: list[Digest] = Field(max_length=MAX_UPLOAD_PARTS)
    project_id: uuid.UUID | None = None


class UploadPartUrls(BaseModel):
    """One presigned PUT per part; null where the part is already stored."""

    urls: list[str | None]


class UploadComplete(BaseModel):
    """Finish an upload; ``parts`` is set for a chunked blob."""

    hash: Digest
    size: int = Field(ge=0)
    parts: list[Digest] | None = Field(default=None, max_length=MAX_UPLOAD_PARTS)
    project_id: uuid.UUID | None = None


SnapshotCauseName = Literal["run", "turn", "upload", "write", "backfill", "template"]


class SnapshotFile(BaseModel):
    """One file of a snapshot with the metadata that restores it."""

    path: PathText
    hash: Digest
    size: int = Field(ge=0)
    mtime_ns: int | None = None
    mode: Mode | None = None
    # Whether git tracks the path where the snapshot was published.
    tracked: bool = False


class SnapshotEntry(BaseModel):
    """An empty folder or an in-project symlink of a snapshot, no blob behind it."""

    path: PathText
    kind: Literal["dir", "link"]
    target: LinkTarget | None = None
    mtime_ns: int | None = None
    mode: Mode | None = None

    @model_validator(mode="after")
    def _target_fits_kind(self) -> Self:
        if (self.kind == "link") != (self.target is not None):
            msg = "a link needs a target and a dir has none"
            raise ValueError(msg)
        return self


class SnapshotPublish(BaseModel):
    """A snapshot request, exactly one of ``version`` and ``base_version``.

    ``version`` is the exact next version. ``base_version`` is a proposal the hub
    merges by path ownership, 0 meaning from nothing.
    """

    version: int | None = Field(None, ge=1, le=MAX_VERSION)
    base_version: int | None = Field(None, ge=0, le=MAX_VERSION)
    bundle_hash: Digest | None = None
    refs_digest: Digest | None = None
    origin_url: str | None = Field(None, max_length=2048)
    pinned_ref: Name | None = None
    git_sha: GitSha | None = None
    # Tracked symlinks, path to target.
    tracked_links: dict[PathText, LinkTarget] = Field({}, max_length=MAX_SNAPSHOT_FILES)
    run_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    cause: SnapshotCauseName
    files: list[SnapshotFile] = Field(max_length=MAX_SNAPSHOT_FILES)
    entries: list[SnapshotEntry] = Field([], max_length=MAX_SNAPSHOT_FILES)
    # Paths of the base a site could not restore: the proposal leaves them as the
    # hub has them, and its rows at or under them are ignored.
    held: list[PathText] = Field([], max_length=MAX_SNAPSHOT_FILES)

    @model_validator(mode="after")
    def _one_of_version_and_base(self) -> Self:
        if (self.version is None) == (self.base_version is None):
            msg = "send exactly one of version and base_version"
            raise ValueError(msg)
        return self


class SnapshotPublished(BaseModel):
    """The version now current for the request, ``written`` false for a replay."""

    version: int
    written: bool
    merged: bool = False
    # Paths where the proposal overwrote a different change made on the hub.
    conflicts: list[str] = []


class SnapshotResponse(BaseModel):
    project_id: uuid.UUID
    version: int
    bundle_hash: str | None
    # The template's bundle, which a thin `bundle_hash` restores only on top of.
    base_bundle_hash: str | None
    refs_digest: str | None
    origin_url: str | None
    pinned_ref: str | None
    git_sha: str | None
    tracked_links: dict[str, str]
    base_version: int
    run_id: uuid.UUID | None
    message_id: uuid.UUID | None
    cause: SnapshotCauseName
    created_at: datetime
    files: list[SnapshotFile]
    entries: list[SnapshotEntry]
