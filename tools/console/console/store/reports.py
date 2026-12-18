"""The feedback report as the app's client posts it, and as the store keeps it."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, BeforeValidator, Field


class FeedbackContext(BaseModel):
    """Where a report came from, as the app's client states it."""

    service_name: str
    mode: Literal["local", "server"]
    app_version: str
    route: str
    user_agent: str
    session_id: UUID | None = None
    user_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    reporter: str | None = Field(default=None, max_length=254)


class ClientError(BaseModel):
    at: str
    kind: str
    message: str


class ApiFailure(BaseModel):
    at: str
    method: str
    path: str
    status: int
    request_id: str | None = None


class Viewport(BaseModel):
    width: int
    height: int
    device_pixel_ratio: float


class WebGL(BaseModel):
    webgl2: bool
    renderer: str | None = None


class MapLayer(BaseModel):
    id: str
    type: str
    visible: bool


class MapState(BaseModel):
    """An open map; `center` and `zoom` are null while it has no camera yet."""

    center: list[float] | None = Field(default=None, min_length=2, max_length=2)
    zoom: float | None = None
    layers: list[MapLayer] = Field(default_factory=list, max_length=50)


class ClientEnvironment(BaseModel):
    """What the app's client saw when the report was sent."""

    viewport: Viewport
    webgl: WebGL
    theme: Literal["light", "dark"]
    project_id: str | None = None
    network_id: str | None = None
    map: MapState | None = None
    recent_routes: list[Annotated[str, Field(max_length=2048)]] = Field(
        default_factory=list, max_length=10
    )


class AssistantToolCall(BaseModel):
    """One assistant tool call; `args` and `error` are serialized JSON or text."""

    name: str
    args: str
    error: str | None = None


class AssistantContext(BaseModel):
    """The assistant message a report was drafted from and its tool calls."""

    message_id: UUID
    tool_calls: list[AssistantToolCall] = Field(default_factory=list)


class FeedbackDiagnostics(BaseModel):
    client_errors: list[ClientError] = Field(default_factory=list, max_length=50)
    client_warnings: Annotated[
        list[ClientError], BeforeValidator(lambda v: [] if v is None else v)
    ] = Field(default_factory=list, max_length=50)
    environment: ClientEnvironment | None = None
    api_failures: list[ApiFailure] = Field(default_factory=list, max_length=50)
    snapshot: dict[str, Any] | None = None
    assistant: AssistantContext | None = None


class FeedbackImage(BaseModel):
    """One screenshot: base64 `data`, decoded by the route."""

    name: str
    media_type: Literal["image/png", "image/jpeg"]
    data: str


class FeedbackIn(BaseModel):
    """The body of `POST /api/feedback`."""

    kind: Literal["bug", "idea", "other"]
    comment: str = Field(min_length=1, max_length=4000)
    contact: str | None = Field(default=None, max_length=128)
    origin: Literal["dialog", "assistant"] | None = None
    context: FeedbackContext
    diagnostics: FeedbackDiagnostics = Field(default_factory=FeedbackDiagnostics)
    images: list[FeedbackImage] = Field(default_factory=list, max_length=3)
