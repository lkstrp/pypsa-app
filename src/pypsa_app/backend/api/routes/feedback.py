"""The feedback relay: the Send feedback dialog posts here, the app forwards it.

Mounted in `main.py` only when a feedback sink is configured.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pydantic import BeforeValidator

from pypsa_app.backend.api.deps import get_active_user
from pypsa_app.backend.api.ratelimit import rate_limit_feedback
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.feedback import FeedbackReport
from pypsa_app.backend.services.feedback_relay import drop_server_snapshot, relay

router = APIRouter()


@router.post("/feedback", dependencies=[Depends(rate_limit_feedback)])
def submit(
    body: Annotated[FeedbackReport, BeforeValidator(drop_server_snapshot)],
    user: Annotated[User, Depends(get_active_user)],
) -> Response:
    """Forward the report to the console; its status and JSON body come back as-is."""
    result = relay(body, user)
    if result.body is None:
        return Response(status_code=204, headers=result.headers)
    return JSONResponse(
        result.body, status_code=result.status_code, headers=result.headers
    )
