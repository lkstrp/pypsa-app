"""The turn a metering test books usage on, the rows it reads back, and the app's
model over a scripted transport."""

import asyncio
import logging
import threading
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent.model import _KeyMaskingModel
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.models import AgentMessage, LedgerEntry, MessageStatus
from pypsa_app.backend.services.metering.entries import UsageContext
from pypsa_app.backend.services.metering.llm import MeteredModel
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

type Handler = Callable[
    [httpx.Request], httpx.Response | Coroutine[Any, Any, httpx.Response]
]


def metered_model(handler: Handler, *, name: str = "m") -> MeteredModel:
    """The model `build_model` returns, with `handler` as its provider.

    It never retries, so a refused call costs a test no backoff.
    """
    client = AsyncOpenAI(
        api_key="unused",
        base_url="http://llm.test/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    provider = OpenAIProvider(openai_client=client)
    return MeteredModel(_KeyMaskingModel(name, provider=provider, api_key=None))


def completion(
    message: dict | None = None, *, model: str = "m", usage: dict | None = None
) -> dict:
    """The body of a reply that is not streamed."""
    body = {
        "id": "x",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "hi", **(message or {})},
            }
        ],
    }
    return body if usage is None else {**body, "usage": usage}


class MeteredTurn:
    """A streaming assistant row, and the usage context of its turn."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.user = add_user(db)
        self.project = add_project(db, self.user)
        session = add_session(db, self.user, self.project)
        self.message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
        db.add(self.message)
        db.commit()
        self.ctx = UsageContext(self.user.id, self.project.id, self.message.id)

    def rows(self) -> list[LedgerEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(LedgerEntry)))

    def columns(self) -> tuple[int | None, ...]:
        """The input, output, cache read and cache write tokens on the message."""
        self.db.expire_all()
        m = self.db.get(AgentMessage, self.message.id)
        return (
            m.input_tokens,
            m.output_tokens,
            m.cache_read_tokens,
            m.cache_write_tokens,
        )


@asynccontextmanager
async def held_insert() -> AsyncGenerator[asyncio.Event]:
    """Hold back ledger inserts for the block, then wait until they are written.

    The yielded event is set once an insert is held.
    """
    loop = asyncio.get_running_loop()
    reached, go_on = asyncio.Event(), threading.Event()

    def hold(_conn, _cursor, statement: str, *_: object) -> None:
        if statement.startswith("INSERT INTO ledger"):
            loop.call_soon_threadsafe(reached.set)
            go_on.wait(10)

    before = asyncio.all_tasks()
    engine = get_engine()
    event.listen(engine, "before_cursor_execute", hold)
    try:
        yield reached
    finally:
        go_on.set()
        # A cancelled write goes on in a task of its own.
        written = asyncio.all_tasks() - before
        await asyncio.wait_for(asyncio.gather(*written), 10)
        event.remove(engine, "before_cursor_execute", hold)


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]
