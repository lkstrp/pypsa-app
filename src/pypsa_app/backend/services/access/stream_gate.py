"""Re-check the access behind an open stream."""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping

logger = logging.getLogger(__name__)

RECHECK_SECONDS = 60.0


class StreamGate:
    """Run ``check`` again once per ``RECHECK_SECONDS``, and stay shut after a no."""

    def __init__(
        self,
        check: Callable[[], bool],
        *,
        subject: Mapping[str, str] | None = None,
    ) -> None:
        """``subject`` names what is checked, for the log line of a failed check."""
        self._check = check
        self._subject = subject
        # The route has just authorized, so the first check is an interval away.
        self._checked_at = time.monotonic()
        self._refused = False

    async def allows(self) -> bool:
        """Whether the stream may go on, checking in a thread when one is due."""
        if self._refused:
            return False
        if time.monotonic() - self._checked_at < RECHECK_SECONDS:
            return True
        try:
            allowed = await asyncio.to_thread(self._check)
        except Exception:
            # Closing is safe, as the client reconnects through the route.
            logger.warning(
                "Access check of an open stream failed",
                exc_info=True,
                extra=self._subject,
            )
            allowed = False
        self._checked_at = time.monotonic()
        self._refused = not allowed
        return allowed


__all__ = ["RECHECK_SECONDS", "StreamGate"]
