"""Retry a refused store call by time and a broken one by count."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from ._client import StoreError

# Longest a store may keep refusing, counted from its first refusal.
PATIENCE = 600.0
# The app's rate limit window is a minute.
MIN_WAIT, MAX_WAIT = 1.0, 60.0
BACKOFF = (1.0, 2.0, 4.0, 8.0, 16.0)


class Refused429(Exception):  # noqa: N818
    """The store asks to come back after `retry_after` seconds."""

    def __init__(self, retry_after: float, error: StoreError) -> None:
        super().__init__(retry_after, error)
        self.retry_after = retry_after
        self.error = error


class Broken(Exception):  # noqa: N818
    """The connection or the server failed the call."""

    def __init__(self, error: StoreError) -> None:
        super().__init__(error)
        self.error = error


def once[T](call: Callable[[], T]) -> T:
    """Make `call` a single time, raising the error it carries."""
    try:
        return call()
    except (Refused429, Broken) as e:
        # `from` keeps the request's own exception, which may quote a signed URL,
        # out of the traceback.
        raise e.error from e.error.__cause__


def patiently[T](call: Callable[[], T]) -> T:
    """Make `call` until it returns, or the store has had its chance."""
    backoff = iter(BACKOFF)
    first_refusal = None
    while True:
        try:
            return call()
        except Refused429 as e:
            now = time.monotonic()
            first_refusal = now if first_refusal is None else first_refusal
            if now - first_refusal >= PATIENCE:
                raise e.error from e.error.__cause__
            time.sleep(min(max(e.retry_after, MIN_WAIT), MAX_WAIT))
        except Broken as e:
            wait = next(backoff, None)
            if wait is None:
                raise e.error from e.error.__cause__
            time.sleep(wait)
