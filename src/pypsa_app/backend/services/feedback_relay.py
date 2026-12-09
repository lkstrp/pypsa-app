"""Relay a feedback report to the console sink, adding the server-side context."""

import logging
import os
from dataclasses import dataclass, field
from typing import Any

import httpx

from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.models import User
from pypsa_app.backend.observability.pseudonym import DEFAULT_SERVICE_NAME, hash_id
from pypsa_app.backend.schemas.feedback import (
    FeedbackRelayBody,
    FeedbackRelayContext,
    FeedbackReport,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_TIMEOUT = 10.0


@dataclass
class RelayResult:
    """The console's answer, or the 502 standing in for it."""

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)


def build_body(
    report: FeedbackReport,
    user: User,
) -> dict[str, Any]:
    """The console body: the report plus the server-side context, no server snapshot."""
    pseudonymized = settings.feedback_pseudonymized
    salt = settings.telemetry_salt
    user_hash = (
        hash_id(user.id)
        if pseudonymized and salt is not None and salt.get_secret_value()
        else None
    )
    diagnostics = report.diagnostics
    if pseudonymized:
        diagnostics = diagnostics.model_copy(update={"snapshot": None})
    body = FeedbackRelayBody(
        kind=report.kind,
        comment=report.comment,
        contact=report.contact,
        context=FeedbackRelayContext(
            **report.context.model_dump(),
            service_name=os.environ.get("OTEL_SERVICE_NAME") or DEFAULT_SERVICE_NAME,
            mode=settings.mode,
            app_version=__version__,
            user_hash=user_hash,
        ),
        diagnostics=diagnostics,
        images=report.images,
    )
    return body.model_dump(mode="json")


def relay(
    report: FeedbackReport,
    user: User,
) -> RelayResult:
    """Post the report to the sink; return its status, JSON body and Retry-After."""
    headers = {}
    bearer = settings.feedback_sink_bearer
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        response = httpx.post(
            str(settings.feedback_sink),
            json=build_body(report, user),
            headers=headers,
            timeout=_TIMEOUT,
        )
    except httpx.TransportError:
        logger.warning(
            "Feedback sink %s is unreachable",
            httpx.URL(str(settings.feedback_sink)).host,
            exc_info=True,
        )
        return RelayResult(502, {"detail": "The feedback sink is unreachable."})
    if response.status_code == httpx.codes.UNAUTHORIZED:
        # The sink refused the app's bearer, not the user's session; a 401 would
        # make the client redirect to /login and drop the report.
        logger.warning(
            "Feedback sink %s refused the bearer token",
            httpx.URL(str(settings.feedback_sink)).host,
        )
        return RelayResult(502, {"detail": "The feedback sink refused this app."})
    try:
        body = response.json()
    except ValueError:
        body = {"detail": "The feedback sink sent a response that is not JSON."}
    passed = {}
    if "retry-after" in response.headers:
        passed["Retry-After"] = response.headers["retry-after"]
    return RelayResult(response.status_code, body, passed)
