"""The feedback relay: the Send feedback dialog posts here, the app forwards it.

Mounted in `main.py` only when a feedback sink is configured.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from pypsa_app.backend.api.deps import get_active_user
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.feedback import FeedbackReport
from pypsa_app.backend.services.feedback_relay import relay

router = APIRouter()


@router.post("/feedback")
def submit(
    body: FeedbackReport,
    user: Annotated[User, Depends(get_active_user)],
) -> JSONResponse:
    """Forward the report to the console; its status and JSON body come back as-is."""
    result = relay(body, user)
    return JSONResponse(
        result.body, status_code=result.status_code, headers=result.headers
    )
