"""HTTP client for the exec host: a `JobSurface`, an `Executor` and an `EnvSurface`."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Mapping
from typing import Any
from uuid import uuid4

import httpx
from pydantic import ValidationError

from runner._control import Stream
from runner._errors import (
    HostUnreachableError,
    RuntimeUnavailableError,
    TransportError,
)
from runner._models import (
    HealthResponse,
    JobCreate,
    JobStatusResponse,
    TailResponse,
    UsageSample,
)
from runner.calls import Call, EnvRef, ExecResult, JobClass, dropped_at, see_out
from runner.exechost._wire import (
    CALL_HEADER,
    RUNTIME_HEADER,
    STREAM_NO_RESULT,
    EnsureEnvRequest,
    ErrorBody,
    exception_for,
)

__all__ = ["ExecHostClient"]

logger = logging.getLogger(__name__)

# Job-surface calls answer at once; a stalled host must not wedge their callers.
_JOB_TIMEOUT = httpx.Timeout(10.0, read=30.0)
# A call holds its response open for as long as the command runs.
_CALL_TIMEOUT = httpx.Timeout(10.0, read=None)
_HTTP_ERROR = 400
# Between two tries to have a dropped call's end confirmed.
_END_PAUSE = 0.5
# A guest lives at most this long past its call's timeout.
_GUEST_OVERRUN = 30
# Raised before a request is sent.
_CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def _unreachable(exc: Exception) -> TransportError:
    """Return the error for a request `httpx` could not complete."""
    cls = HostUnreachableError if isinstance(exc, _CONNECT_ERRORS) else TransportError
    return cls(f"exec host unreachable: {exc!r}")


def _error_for(response: httpx.Response) -> Exception:
    """Return the exception a non-2xx `response` stands for."""
    try:
        return exception_for(ErrorBody.model_validate_json(response.content))
    except ValidationError:
        msg = f"exec host answered {response.status_code} with a non-JSON error body"
        return TransportError(msg)


def _parse_line(raw: str) -> str | ExecResult | Exception:
    """Parse the item one NDJSON line of a call stream stands for.

    An `error` line comes back as the exception to raise, a malformed line as a
    `TransportError`.
    """
    try:
        item = json.loads(raw)
    except json.JSONDecodeError:
        msg = f"exec host sent a non-JSON stream line: {raw[:80]!r}"
        return TransportError(msg)
    try:
        if "line" in item:
            return str(item["line"])
        if "result" in item:
            return ExecResult.model_validate(item["result"])
        if "error" in item:
            return exception_for(ErrorBody.model_validate(item["error"]))
    except (ValidationError, TypeError):
        msg = f"exec host sent a malformed stream line: {raw[:80]!r}"
        return TransportError(msg)
    msg = f"exec host sent an unexpected stream line: {raw[:80]!r}"
    return TransportError(msg)


class ExecHostClient:
    """Talks to `exec-host`, surfacing every failure as a runner exception.

    With `expected_runtime` set, no job, call or env install reaches a host until
    its `/health` reports that runtime, and every request names that runtime in
    `X-Exec-Runtime`, which the host refuses when it runs another one. A host
    swapped while the client sat idle is so caught on its next request.
    """

    # The exec host resolves pixi on its own PATH.
    pixi = "pixi"

    def __init__(
        self,
        base_url: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        expected_runtime: str | None = None,
    ) -> None:
        self._expected_runtime = expected_runtime
        self._verified = False
        self._call_cpus: dict[str, int] = {}
        headers = {"Authorization": f"Bearer {secret}"}
        if expected_runtime is not None:
            headers[RUNTIME_HEADER] = expected_runtime
        self._http = httpx.AsyncClient(
            base_url=base_url, headers=headers, transport=transport
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        limits: httpx.Timeout = _JOB_TIMEOUT,
    ) -> httpx.Response:
        try:
            response = await self._http.request(
                method, url, json=json, params=params, timeout=limits
            )
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            self._verified = False
            raise _unreachable(exc) from exc
        if response.status_code >= _HTTP_ERROR:
            raise self._refusal(response)
        return response

    def _refusal(self, response: httpx.Response) -> Exception:
        """Return the exception for a non-2xx `response`.

        The runtime check is dropped when the host refused the runtime.
        """
        exc = _error_for(response)
        if isinstance(exc, RuntimeUnavailableError):
            self._verified = False
        return exc

    async def start(self) -> None:
        """Probe `/health`, refusing a host whose runtime is not the expected one."""
        health = await self.health()
        if self._expected_runtime is not None:
            if health.runtime != self._expected_runtime:
                self._verified = False
                msg = (
                    f"exec host reports runtime {health.runtime}, "
                    f"expected {self._expected_runtime}"
                )
                raise RuntimeUnavailableError(msg)
            self._verified = True
        self._call_cpus = health.call_cpus or {}

    def vm_cpus(self, job: JobClass) -> int:
        """Return `job`'s VM CPU count as `start` last read it, 0 if unknown."""
        return self._call_cpus.get(job, 0)

    async def _require_verified(self) -> None:
        if self._expected_runtime is not None and not self._verified:
            await self.start()

    async def stop(self) -> None:
        await self._http.aclose()

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        await self._require_verified()
        response = await self._request(
            "PUT", f"/jobs/{job_id}", json=spec.model_dump(mode="json")
        )
        return JobStatusResponse.model_validate(response.json()), (
            response.status_code == 201  # noqa: PLR2004 HTTP Created
        )

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        response = await self._request(
            "GET", f"/jobs/{job_id}", params={"workdir": workdir}
        )
        return JobStatusResponse.model_validate(response.json())

    async def tail(
        self, job_id: str, workdir: str, stream: Stream, offset: int, limit: int
    ) -> TailResponse:
        response = await self._request(
            "GET",
            f"/jobs/{job_id}/tail",
            params={
                "workdir": workdir,
                "stream": stream,
                "offset": offset,
                "limit": limit,
            },
        )
        return TailResponse.model_validate(response.json())

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        response = await self._request(
            "GET",
            f"/jobs/{job_id}/usage",
            params={"workdir": workdir, "final": final},
        )
        return [UsageSample.model_validate(item) for item in response.json()]

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        response = await self._request(
            "POST", f"/jobs/{job_id}/cancel", params={"workdir": workdir}
        )
        return JobStatusResponse.model_validate(response.json())

    async def delete(self, job_id: str, workdir: str) -> None:
        await self._request("DELETE", f"/jobs/{job_id}", params={"workdir": workdir})

    async def health(self) -> HealthResponse:
        response = await self._request("GET", "/health")
        return HealthResponse.model_validate(response.json())

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        """Yield each stdout line, then the result.

        A call that can write its workdir and is dropped before its end, by a cancel
        or a lost connection, is only left once the host has torn it down.
        """
        await self._require_verified()
        body = call.model_dump(mode="json")
        call_id = uuid4().hex
        over = call.policy.workdir_readonly
        try:
            async with self._http.stream(
                "POST",
                "/calls/stream",
                json=body,
                headers={CALL_HEADER: call_id},
                timeout=_CALL_TIMEOUT,
            ) as response:
                if response.status_code >= _HTTP_ERROR:
                    await response.aread()
                    over = True
                    raise self._refusal(response)
                async for raw in response.aiter_lines():
                    if not raw:
                        continue
                    outcome = _parse_line(raw)
                    over = over or not isinstance(outcome, str | TransportError)
                    if isinstance(outcome, Exception):
                        raise outcome
                    yield outcome
                    if isinstance(outcome, ExecResult):
                        return
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            self._verified = False
            over = over or isinstance(exc, _CONNECT_ERRORS)
            raise _unreachable(exc) from exc
        finally:
            if not over:
                dropped_at.set(time.monotonic())
                await self._see_out(call_id, call.timeout + _GUEST_OVERRUN)
        raise TransportError(STREAM_NO_RESULT)

    async def _see_out(self, call_id: str, limit: float) -> None:
        """Run `_confirm_end` to its end, raising a cancel that landed in it after."""
        ending = asyncio.ensure_future(self._confirm_end(call_id, limit))
        cancelled = await see_out(ending)
        ending.result()
        if cancelled is not None:
            raise cancelled

    async def _confirm_end(self, call_id: str, limit: float) -> None:
        """Ask the host until it confirms the call's end, for `limit` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit
        while True:
            try:
                await self._request("POST", f"/calls/{call_id}/end")
            except TransportError as exc:
                if loop.time() >= deadline:
                    logger.warning(
                        "The end of a dropped call was never confirmed", exc_info=exc
                    )
                    return
                await asyncio.sleep(_END_PAUSE)
            else:
                return

    async def ensure_env(self, workdir: str) -> EnvRef:
        await self._require_verified()
        body = EnsureEnvRequest(workdir=workdir).model_dump(mode="json")
        response = await self._request(
            "POST", "/envs/ensure", json=body, limits=_CALL_TIMEOUT
        )
        return EnvRef.model_validate(response.json())
