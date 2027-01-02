"""A writing tool call held open around a synchronous test."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from pypsa_app.backend.services.projects.locks import writing_tool_call

if TYPE_CHECKING:
    import uuid
    from collections.abc import Generator


@contextlib.contextmanager
def running_tool_call(project_id: uuid.UUID) -> Generator[None]:
    call = writing_tool_call(project_id)
    with asyncio.Runner() as runner:
        runner.run(call.__aenter__())
        try:
            yield
        finally:
            runner.run(call.__aexit__(None, None, None))
