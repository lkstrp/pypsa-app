"""Read-only project facts for conditions, looked up fresh from a caller's provider."""

from __future__ import annotations

import copy
from collections.abc import Callable

from pydantic import JsonValue

from contextgraph.errors import Refusal, Refused

FactProvider = Callable[[str, str], JsonValue]
"""Returns the current value of a fact, called as `(session_id, name)`."""


class Facts:
    """The facts one node declared, read through the provider on every access.

    It caches and stores nothing, and hands out a deep copy of each value.
    """

    def __init__(
        self, declared: tuple[str, ...], provider: FactProvider | None, session_id: str
    ) -> None:
        self._declared = declared
        self._provider = provider
        self._session_id = session_id

    def __getitem__(self, name: str) -> JsonValue:
        if name not in self._declared:
            msg = f"the node did not declare the fact {name}"
            raise Refused(Refusal.FACT_UNDECLARED, msg)
        if self._provider is None:
            msg = f"no fact provider to read {name}"
            raise Refused(Refusal.NO_FACT_PROVIDER, msg)
        return copy.deepcopy(self._provider(self._session_id, name))
