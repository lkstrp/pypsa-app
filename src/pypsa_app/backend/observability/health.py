"""Deep health checks, one verdict per dependency, computed on request.

Aggregates injected probes, each defined beside what it probes.
`boot.install_health_probes` picks the set for the deployment shape.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal, Protocol, TypedDict

logger = logging.getLogger(__name__)

# "unconfined" never degrades the aggregate status, unlike "unhealthy".
CheckStatus = Literal["healthy", "unhealthy", "skipped", "unconfined"]

PROBE_TIMEOUT = 3.0
# Probes that talk over httpx time out inside `PROBE_TIMEOUT`, so their own
# error reaches the report instead of the generic "no answer" one.
CLIENT_TIMEOUT = PROBE_TIMEOUT - 0.5
HEALTH_TTL = 3.0


class Check(TypedDict):
    status: CheckStatus
    detail: str  # "" when healthy, unless the detail is the point (e.g. cache type)


SKIPPED: Check = {"status": "skipped", "detail": ""}


class HealthReport(TypedDict):
    status: Literal["healthy", "degraded", "unhealthy"]
    version: str
    mode: Literal["local", "server"]
    checks: dict[str, Check]


class Probe(Protocol):
    """One dependency's health check, named for its key in the report.

    `check` never raises for a dependency failure, it returns a `Check`.
    """

    name: str

    async def check(self) -> Check: ...


class SkippedProbe:
    """A probe slot this deployment shape does not use."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def check(self) -> Check:
        return SKIPPED


class SettingsProbe:
    """Whether every stored setting is in force."""

    name = "settings"

    def __init__(self, dropped: Callable[[], Mapping[str, str]]) -> None:
        self._dropped = dropped

    async def check(self) -> Check:
        # Names only: `/health` is public.
        names = ", ".join(sorted(self._dropped()))
        return unhealthy(names) if names else healthy()


def healthy(detail: str = "") -> Check:
    return {"status": "healthy", "detail": detail}


def unhealthy(detail: str) -> Check:
    return {"status": "unhealthy", "detail": detail}


def unconfined(detail: str) -> Check:
    return {"status": "unconfined", "detail": detail}


async def _guarded(probe: Probe) -> Check:
    """Run one probe within `PROBE_TIMEOUT`, a timeout or raise is `unhealthy`."""
    try:
        return await asyncio.wait_for(probe.check(), PROBE_TIMEOUT)
    except TimeoutError:
        return unhealthy(f"no answer within {PROBE_TIMEOUT:.0f}s")
    except Exception:
        logger.warning("Health probe %s failed", probe.name, exc_info=True)
        return unhealthy("check failed")


async def check_health(
    probes: Sequence[Probe],
    *,
    version: str,
    mode: Literal["local", "server"],
) -> HealthReport:
    """Return the report `/health` publishes.

    It holds one status per probe plus an overall status.

    `unhealthy` when the database is down, `degraded` when only some other check failed,
    `healthy` otherwise. `unconfined` is informational and never degrades the aggregate.
    The probes run concurrently, so a slow agent and exec host stay under the compose
    healthcheck's own 5s client timeout.
    """
    results = await asyncio.gather(*(_guarded(probe) for probe in probes))
    checks = {probe.name: result for probe, result in zip(probes, results, strict=True)}

    database = checks.get("database")
    if database is not None and database["status"] == "unhealthy":
        status: Literal["healthy", "degraded", "unhealthy"] = "unhealthy"
    elif any(check["status"] == "unhealthy" for check in checks.values()):
        status = "degraded"
    else:
        status = "healthy"

    return {"status": status, "version": version, "mode": mode, "checks": checks}


class SharedHealth:
    """One probe round, shared between callers for `HEALTH_TTL` seconds.

    Per process on purpose, since it reports this process's own probes.
    """

    def __init__(self) -> None:
        self._report: HealthReport | None = None
        self._completed = 0.0
        self._lock = asyncio.Lock()

    def _fresh(self) -> HealthReport | None:
        if time.monotonic() - self._completed < HEALTH_TTL:
            return self._report
        return None

    async def report(
        self, compute: Callable[[], Awaitable[HealthReport]]
    ) -> HealthReport:
        """Return a fresh report, running `compute` only if there is none."""
        if fresh := self._fresh():
            return fresh
        async with self._lock:
            if fresh := self._fresh():
                return fresh
            self._report = await compute()
            self._completed = time.monotonic()
            return self._report
