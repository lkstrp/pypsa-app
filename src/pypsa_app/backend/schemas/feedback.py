"""Feedback relay schemas, mirroring the console's `POST /api/feedback` contract."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# Base64 length of the dialog's 2 MiB image cap (images.ts MAX_IMAGE_BYTES).
_IMAGE_B64_MAX = 4 * -(-2 * 1024 * 1024 // 3)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedbackReportContext(_Strict):
    """Where the report came from, as the client states it."""

    route: str
    user_agent: str
    session_id: UUID | None = None


class ClientError(_Strict):
    at: str
    kind: str
    message: str


class ApiFailure(_Strict):
    at: str
    method: str
    path: str
    status: int
    request_id: str | None = None


class FeedbackDiagnostics(_Strict):
    client_errors: list[ClientError] = Field(default_factory=list, max_length=50)
    api_failures: list[ApiFailure] = Field(default_factory=list, max_length=50)
    snapshot: dict[str, Any] | None = None


class FeedbackImage(_Strict):
    """One screenshot: base64 `data`, capped at the dialog's 2 MiB per image."""

    name: str = Field(max_length=255)
    media_type: Literal["image/png", "image/jpeg"]
    data: str = Field(max_length=_IMAGE_B64_MAX)


class FeedbackReport(_Strict):
    """The body of the app's `POST /feedback`, sent by the Send feedback dialog."""

    kind: Literal["bug", "idea", "other"]
    comment: str = Field(min_length=1, max_length=4000)
    contact: str | None = Field(default=None, max_length=128)
    context: FeedbackReportContext
    diagnostics: FeedbackDiagnostics = Field(default_factory=FeedbackDiagnostics)
    images: list[FeedbackImage] = Field(default_factory=list, max_length=3)


class FeedbackRelayContext(FeedbackReportContext):
    """The report context plus what only the server knows."""

    service_name: str
    mode: Literal["local", "server"]
    app_version: str
    user_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class FeedbackRelayBody(_Strict):
    """What the console receives."""

    kind: Literal["bug", "idea", "other"]
    comment: str
    contact: str | None
    context: FeedbackRelayContext
    diagnostics: FeedbackDiagnostics
    images: list[FeedbackImage]
