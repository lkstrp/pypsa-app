"""Feedback relay schemas, mirroring the console's `POST /api/feedback` contract."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.limits import Name, cut_to, json_object

# Base64 length of the dialog's 2 MiB image cap (images.ts MAX_IMAGE_BYTES).
_IMAGE_B64_MAX = 4 * -(-2 * 1024 * 1024 // 3)
# Mirrors SNAPSHOT_MAX_BYTES in features/feedback/snapshot.ts.
_SNAPSHOT_MAX_BYTES = 256 * 1024
_URL_MAX = 2048
_USER_AGENT_MAX = 512
_RENDERER_MAX = 256
_LAYER_ID_MAX = 256
_MESSAGE_MAX = 4000
# A report comment's length cap and the cap on its assistant tool calls,
# shared with the assistant's draft_feedback tool.
COMMENT_MAX = 4000
TOOL_CALLS_MAX = 10
_ERROR_KIND_MAX = 32
_TIMESTAMP_MAX = 64
_REQUEST_ID_MAX = 256
_TOOL_NAME_MAX = 128
_TOOL_TEXT_MAX = 2000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeedbackReportContext(_Strict):
    """Where the report came from, as the client states it."""

    route: str = Field(max_length=_URL_MAX)
    # The dialog sends `navigator.userAgent` uncut, so cut rather than refuse.
    user_agent: Annotated[str, *cut_to(_USER_AGENT_MAX)]
    session_id: UUID | None = None


class ClientError(_Strict):
    at: str = Field(max_length=_TIMESTAMP_MAX)
    kind: str = Field(max_length=_ERROR_KIND_MAX)
    message: str = Field(max_length=_MESSAGE_MAX)


class ApiFailure(_Strict):
    at: str = Field(max_length=_TIMESTAMP_MAX)
    method: str = Field(max_length=_URL_MAX)
    path: str = Field(max_length=_URL_MAX)
    status: int
    request_id: str | None = Field(default=None, max_length=_REQUEST_ID_MAX)


class FeedbackViewport(_Strict):
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    device_pixel_ratio: float = Field(gt=0)


class FeedbackWebgl(_Strict):
    webgl2: bool
    # Cut, not refused, like `user_agent`.
    renderer: Annotated[str, *cut_to(_RENDERER_MAX)] | None


class FeedbackMapLayer(_Strict):
    # A map layer id has no length cap of its own, so cut rather than refuse.
    id: Annotated[str, *cut_to(_LAYER_ID_MAX)]
    type: str = Field(max_length=64)
    visible: bool


class FeedbackMap(_Strict):
    """An open map; `center` and `zoom` are null while it has no camera yet."""

    center: tuple[float, float] | None = None  # lng, lat
    zoom: float | None = None
    layers: list[FeedbackMapLayer] = Field(max_length=50)


class FeedbackEnvironment(_Strict):
    viewport: FeedbackViewport
    webgl: FeedbackWebgl
    theme: Literal["light", "dark"]
    project_id: str | None = Field(max_length=_URL_MAX)
    network_id: str | None = Field(max_length=_URL_MAX)
    map: FeedbackMap | None = None
    # Cut, so one overlong past route does not block the report.
    recent_routes: list[Annotated[str, *cut_to(_URL_MAX)]] = Field(
        default_factory=list, max_length=10
    )


class FeedbackToolCall(_Strict):
    """One assistant tool call; `args` and `error` are serialized JSON or text."""

    name: str = Field(max_length=_TOOL_NAME_MAX)
    # Tool arguments have no length cap of their own, so cut rather than refuse.
    args: Annotated[str, *cut_to(_TOOL_TEXT_MAX)]
    error: Annotated[str, *cut_to(_TOOL_TEXT_MAX)] | None = None


class FeedbackAssistantContext(_Strict):
    """The assistant message a report was drafted from and the tool calls behind it."""

    message_id: UUID
    tool_calls: list[FeedbackToolCall] = Field(max_length=TOOL_CALLS_MAX)


class FeedbackDiagnostics(_Strict):
    client_errors: list[ClientError] = Field(default_factory=list, max_length=50)
    client_warnings: list[ClientError] = Field(default_factory=list, max_length=50)
    environment: FeedbackEnvironment | None = None
    api_failures: list[ApiFailure] = Field(default_factory=list, max_length=50)
    # Measured as compact UTF-8 JSON, the way the dialog counts its budget.
    snapshot: Annotated[dict[Name, Any], *json_object(_SNAPSHOT_MAX_BYTES)] | None = (
        None
    )
    assistant: FeedbackAssistantContext | None = None


class FeedbackImage(_Strict):
    """One screenshot: base64 `data`, capped at the dialog's 2 MiB per image."""

    name: str = Field(max_length=255)
    media_type: Literal["image/png", "image/jpeg"]
    data: str = Field(max_length=_IMAGE_B64_MAX)


class FeedbackReport(_Strict):
    """The body of the app's `POST /feedback`, sent by the Send feedback dialog."""

    kind: Literal["bug", "idea", "other"]
    comment: str = Field(min_length=1, max_length=COMMENT_MAX)
    contact: str | None = Field(default=None, max_length=128)
    context: FeedbackReportContext
    diagnostics: FeedbackDiagnostics = Field(default_factory=FeedbackDiagnostics)
    images: list[FeedbackImage] = Field(default_factory=list, max_length=3)
    origin: Literal["dialog", "assistant"] | None = None


class FeedbackRelayContext(FeedbackReportContext):
    """The report context plus what only the server knows."""

    service_name: str
    mode: Literal["local", "server"]
    app_version: str
    user_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    reporter: str | None = Field(default=None, max_length=254)


class FeedbackRelayBody(_Strict):
    """What the console receives."""

    kind: Literal["bug", "idea", "other"]
    comment: str
    contact: str | None
    context: FeedbackRelayContext
    diagnostics: FeedbackDiagnostics
    images: list[FeedbackImage]
    origin: Literal["dialog", "assistant"] | None = None
