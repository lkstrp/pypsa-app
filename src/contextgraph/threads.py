"""Where each step's thread lives, apart from the session state."""

from __future__ import annotations

import json
import threading
from typing import Protocol

from pydantic import JsonValue, TypeAdapter

_ENTRY = TypeAdapter(JsonValue)


class ThreadStore(Protocol):
    """Keeps a thread of JSON entries per (session, step).

    A step the store has never seen has an empty thread. The engine refuses appends to
    a closed step before it calls the store, so the store does not know step status.
    """

    def thread(self, session_id: str, step_id: str) -> tuple[JsonValue, ...]: ...

    def append(self, session_id: str, step_id: str, entry: JsonValue) -> None: ...


class InMemoryThreads:
    """Keeps each entry as JSON text, so every use exercises serialisation."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], list[str]] = {}
        self._lock = threading.Lock()

    def thread(self, session_id: str, step_id: str) -> tuple[JsonValue, ...]:
        with self._lock:
            texts = tuple(self._entries.get((session_id, step_id), ()))
        return tuple(_ENTRY.validate_json(text) for text in texts)

    def append(self, session_id: str, step_id: str, entry: JsonValue) -> None:
        text = json.dumps(entry)
        with self._lock:
            self._entries.setdefault((session_id, step_id), []).append(text)
