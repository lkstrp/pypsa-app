"""Response bodies of the project file listing."""

from typing import Literal

from pydantic import BaseModel, Field

# Which bytes answered: a kept version, or the current files. A run selector
# falls back to the current files for a live or pending run and in local mode.
FileSource = Literal["current", "version"]
SOURCE_DESCRIPTION = (
    '"version" when a kept version answered `at`, "current" when the current '
    "files did, as for a run with no snapshot (live, pending, or local mode)"
)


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
