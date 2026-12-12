"""Refuse a NUL character in client text before it reaches the database.

PostgreSQL text cannot hold NUL, so psycopg2 raises a bare `ValueError` on any
str parameter carrying one. Checking at the request turns that into a 422.
"""

import json
from typing import Any

from fastapi import Request

from pypsa_app.backend.errors import UnprocessableError

_NUL = "\x00"
_JSON_NUL_ESCAPE = b"\\u0000"


def _holds_nul(value: Any) -> bool:
    if isinstance(value, str):
        return _NUL in value
    if isinstance(value, dict):
        return any(_holds_nul(k) or _holds_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_holds_nul(v) for v in value)
    return False


async def _json_body_holds_nul(request: Request) -> bool:
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return False
    body = await request.body()
    # A raw NUL byte is invalid JSON and refused by body parsing already, so
    # only the escape needs a look. Parse only then, since `\\u0000` is no NUL.
    if _JSON_NUL_ESCAPE not in body:
        return False
    try:
        return _holds_nul(json.loads(body))
    except ValueError:
        return False


async def refuse_nul_text(request: Request) -> None:
    """Raise `UnprocessableError` for a NUL in a query, path or JSON body value."""
    params = [*request.query_params.multi_items(), *request.path_params.items()]
    if any(_holds_nul([key, value]) for key, value in params) or (
        await _json_body_holds_nul(request)
    ):
        msg = "Text must not contain a NUL character"
        raise UnprocessableError(msg)
