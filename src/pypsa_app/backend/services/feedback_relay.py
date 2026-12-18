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
    """The console's answer or the 502 standing in for it, `body=None` for none."""

    status_code: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)


def drop_server_snapshot(data: Any) -> Any:
    """Before validation, drop the snapshot the server would discard anyway."""
    if not settings.feedback_pseudonymized or not isinstance(data, dict):
        return data
    diagnostics = data.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return data
    return {**data, "diagnostics": {**diagnostics, "snapshot": None}}


def build_body(
    report: FeedbackReport,
    user: User,
) -> dict[str, Any]:
    """Return the console body: the report plus the server-side context."""
    pseudonymized = settings.feedback_pseudonymized
    salt = settings.infra.telemetry_salt
    user_hash = (
        hash_id(user.id)
        if pseudonymized and salt is not None and salt.get_secret_value()
        else None
    )
    reporter = (
        user.email
        if user.email and user.email.lower() in settings.infra.feedback_staff_emails
        else None
    )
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
            reporter=reporter,
        ),
        diagnostics=report.diagnostics,
        images=report.images,
        origin=report.origin,
    )
    # The spec sends no `reporter` key at all for non-staff users, not null.
    exclude = {"context": {"reporter"}} if reporter is None else None
    return body.model_dump(mode="json", exclude=exclude)


def relay(
    report: FeedbackReport,
    user: User,
) -> RelayResult:
    """Post the report to the sink and return its answer, an empty 2xx as a 204."""
    headers = {}
    bearer = settings.feedback_sink_bearer
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        response = httpx.post(
            str(settings.infra.feedback_sink),
            json=build_body(report, user),
            headers=headers,
            timeout=_TIMEOUT,
        )
    except httpx.TransportError:
        logger.warning(
            "Feedback sink %s is unreachable",
            httpx.URL(str(settings.infra.feedback_sink)).host,
            exc_info=True,
        )
        return RelayResult(502, {"detail": "The feedback sink is unreachable."})
    if response.status_code == httpx.codes.UNAUTHORIZED:
        # The sink refused the app's bearer, not the user's session; a 401 would
        # make the client redirect to /login and drop the report.
        logger.warning(
            "Feedback sink %s refused the bearer token",
            httpx.URL(str(settings.infra.feedback_sink)).host,
        )
        return RelayResult(502, {"detail": "The feedback sink refused this app."})
    passed = {}
    if "retry-after" in response.headers:
        passed["Retry-After"] = response.headers["retry-after"]
    if response.is_success and not response.content:
        return RelayResult(204, None, passed)
    try:
        body = response.json()
    except ValueError:
        body = {"detail": "The feedback sink sent a response that is not JSON."}
    return RelayResult(response.status_code, body, passed)
