"""Request and response bodies of the project file links."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filehost.tokens import LinkAs

MAX_LINK_ITEMS = 200


# Which bytes answered: a kept version, or the current files. A run selector
# falls back to the current files for a live or pending run and in local mode.
FileSource = Literal["current", "version"]
SOURCE_DESCRIPTION = (
    '"version" when a kept version answered `at`, "current" when the current '
    "files did, as for a run with no snapshot (live, pending, or local mode)"
)


class LinkRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    path: str = Field(max_length=1024, description="Project-relative path")
    at: str = Field(
        default="",
        description='"" for the current state, "v<N>" for a version, "run:<id>" '
        "for the version a run produced where one is kept, else the current "
        "files (see `source` on the answer)",
    )
    as_: LinkAs = Field(default="download", alias="as")


class LinkResult(BaseModel):
    url: str
    expires_at: datetime
    digest: str | None
    size: int
    source: FileSource = Field(description=SOURCE_DESCRIPTION)


class LinkError(BaseModel):
    path: str
    status: int
    code: str | None = None
    detail: str
    # The run a live-run or run-version refusal is about.
    run_id: str | None = None
    # The refusal itself, for the redirect route to raise with its extras.
    _cause: DomainError | None = PrivateAttr(default=None)

    @property
    def cause(self) -> DomainError | None:
        return self._cause

    def with_cause(self, cause: DomainError) -> "LinkError":
        self._cause = cause
        return self


class LinksRequest(BaseModel):
    items: list[LinkRequest] = Field(max_length=MAX_LINK_ITEMS)


class LinksResponse(BaseModel):
    items: list[LinkResult | LinkError]


class ProjectFileEntry(BaseModel):
    """One child of a listed directory."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None
    media_type: str | None = Field(
        description="Advisory: a guess from the file extension, never what the file "
        "host serves"
    )
    digest: str | None = Field(
        description="sha256 when a store link, a fresh walk state or a snapshot row "
        "knows it, null otherwise; a listing never hashes"
    )


class ProjectFilesListing(BaseModel):
    """The immediate children of one directory at a point in time."""

    path: str
    at: str
    entries: list[ProjectFileEntry]
    stale: bool = Field(description="A live run may still change the current files")
    run_id: str | None = Field(description="The live run behind `stale`")
    source: FileSource = Field(description=SOURCE_DESCRIPTION)
