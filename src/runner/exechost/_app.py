"""The exec-host FastAPI app, `JobSurface` on `/jobs` and `ExecRuntime` on `/calls`.

Lifespan startup errors must propagate, that is the boot refusal.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncGenerator, Awaitable
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    Query,
    Request,
    Response,
    params,
)
from fastapi.responses import JSONResponse, StreamingResponse

from runner._backend import ShellBackend, build_backend
from runner._control import Stream
from runner._errors import (
    ExecutorError,
    LaunchError,
    PathOutsideRootError,
    TransportError,
)
from runner._models import (
    HealthResponse,
    JobCreate,
    JobStatusResponse,
    TailResponse,
    UsageSample,
)
from runner._protocols import JobSurface
from runner._vm import MicroVMRuntime, MicroVMTransport, VmCap, VmHost, VmSettings
from runner.calls import (
    Call,
    DisabledEnvs,
    EnvRef,
    ExecResult,
    ExecRuntime,
    build_runtime,
)
from runner.exechost._auth import GuardMiddleware, runtime_dependency
from runner.exechost._calls import RunningCalls
from runner.exechost._settings import ExecHostSettings
from runner.exechost._sweep import running_sweep
from runner.exechost._wire import (
    CALL_HEADER,
    ERROR_STATUS,
    STREAM_NO_RESULT,
    EnsureEnvRequest,
    ErrorBody,
    error_body,
)

logger = logging.getLogger(__name__)

_DISCONNECT_POLL = 0.5
_CLIENT_CLOSED = 499
_SERVER_ERROR = 500
_CALLS_DISABLED = "tool calls are disabled on this exec host"
_JOB_RESERVED = "the {job} job class is reserved for the exec host"


class ClientGoneError(Exception):
    """The client disconnected while its call was running."""


def build_surfaces(
    settings: ExecHostSettings,
) -> tuple[JobSurface, ExecRuntime | None, VmHost | None]:
    """Build the shell, runtime and `VmHost` for `settings`.

    They share one `VmCap` under `microvm`. The runtime is `None` under
    `disabled`, which serves no calls.
    """
    vm = VmSettings()
    config = settings.runner_config(vm)
    if settings.runtime == "disabled":
        return build_backend(config, DisabledEnvs()), None, None
    if settings.runtime == "microvm":
        cap = VmCap(settings.max_vms, settings.busy_wait)
        host = VmHost(vm, cap)
        microvm = MicroVMRuntime(host)
        shell = ShellBackend(
            MicroVMTransport(config, host), config, microvm.surface().envs
        )
        return shell, microvm, host
    runtime = build_runtime(
        settings.runtime,
        pixi=config.pixi,
        pixi_path=settings.pixi_path,
        install_timeout=config.install_timeout,
    )
    return build_backend(config, runtime.surface().envs), runtime, None


async def _until_disconnect[T](request: Request, awaitable: Awaitable[T]) -> T:
    """Await `awaitable`, raising `ClientGoneError` and cancelling it on disconnect."""
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=_DISCONNECT_POLL)
            if done:
                return task.result()
            if await request.is_disconnected():
                raise ClientGoneError
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            if not task.cancelled() and (failure := task.exception()) is not None:
                logger.warning(
                    "cancelled call failed during teardown", exc_info=failure
                )


def _json(status: int, body: ErrorBody) -> JSONResponse:
    return JSONResponse(status_code=status, content=body.model_dump())


async def _handle_runner_error(_request: Request, exc: Exception) -> JSONResponse:
    mapped = error_body(exc)
    if mapped is None:  # pragma: no cover
        raise exc
    if mapped[0] >= _SERVER_ERROR:
        logger.warning("exec-host request failed: %s", mapped[1].error, exc_info=exc)
    return _json(*mapped)


async def _handle_client_gone(_request: Request, _exc: Exception) -> Response:
    return Response(status_code=_CLIENT_CLOSED)


def _ndjson(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload) + "\n").encode()


def _get_shell(request: Request) -> JobSurface:
    shell: JobSurface = request.app.state.shell
    return shell


def _get_runtime(request: Request) -> ExecRuntime:
    runtime: ExecRuntime | None = request.app.state.runtime
    if runtime is None:
        raise ExecutorError(_CALLS_DISABLED)
    return runtime


def confine(raw: str, root: Path, *, within: str = "the projects root") -> Path:
    """`raw` resolved, if absolute and strictly inside `root`.

    `within` names `root` in the refusal, which never shows a host path.
    """
    msg = f"path must be absolute and inside {within}"
    path = Path(raw)
    if not path.is_absolute():
        raise PathOutsideRootError(msg)
    try:
        resolved = path.resolve()
    except ValueError:
        raise PathOutsideRootError(msg) from None
    if resolved == root or not resolved.is_relative_to(root):
        raise PathOutsideRootError(msg)
    return resolved


def _get_root(request: Request) -> Path:
    root: Path = request.app.state.projects_root
    return root


RootDep = Annotated[Path, Depends(_get_root)]


def _confined_workdir(root: RootDep, workdir: Annotated[str, Query()]) -> str:
    return str(confine(workdir, root))


ShellDep = Annotated[JobSurface, Depends(_get_shell)]
RuntimeDep = Annotated[ExecRuntime, Depends(_get_runtime)]
WorkdirQuery = Annotated[str, Depends(_confined_workdir)]


def _job_routes(secured: APIRouter, guard: params.Depends) -> None:
    @secured.put("/jobs/{job_id}", status_code=201, dependencies=[guard])
    async def create_job(
        job_id: str,
        spec: JobCreate,
        response: Response,
        backend: ShellDep,
        root: RootDep,
    ) -> JobStatusResponse:
        spec = spec.model_copy(
            update={"workdir_path": str(confine(spec.workdir_path, root))}
        )
        status, created = await backend.create(job_id, spec)
        response.status_code = 201 if created else 200
        return status

    @secured.get("/jobs/{job_id}")
    async def job_status(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> JobStatusResponse:
        return await backend.status(job_id, workdir)

    @secured.get("/jobs/{job_id}/tail")
    async def job_tail(
        job_id: str,
        workdir: WorkdirQuery,
        stream: Stream,
        backend: ShellDep,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1)] = 65536,
    ) -> TailResponse:
        return await backend.tail(job_id, workdir, stream, offset, limit)

    @secured.get("/jobs/{job_id}/usage")
    async def job_usage(
        job_id: str,
        workdir: WorkdirQuery,
        backend: ShellDep,
        *,
        final: Annotated[bool, Query()] = False,
    ) -> list[UsageSample]:
        return await backend.usage(job_id, workdir, final=final)

    @secured.post("/jobs/{job_id}/cancel")
    async def job_cancel(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> JobStatusResponse:
        return await backend.cancel(job_id, workdir)

    @secured.delete("/jobs/{job_id}", status_code=204)
    async def job_delete(
        job_id: str, workdir: WorkdirQuery, backend: ShellDep
    ) -> Response:
        await backend.delete(job_id, workdir)
        return Response(status_code=204)


def _refuse_reserved(call: Call) -> None:
    if call.job in {"install", "run"}:
        raise ExecutorError(_JOB_RESERVED.format(job=call.job))


def _env_routes(secured: APIRouter, guard: params.Depends) -> None:
    @secured.post("/envs/ensure", dependencies=[guard])
    async def ensure_env(
        body: EnsureEnvRequest, request: Request, backend: ShellDep, root: RootDep
    ) -> EnvRef:
        workdir = str(confine(body.workdir, root))
        ref = await _until_disconnect(request, backend.ensure_env(workdir))
        if ref is None:
            msg = "this exec host has no environment store"
            raise LaunchError(msg)
        return ref


def _call_routes(secured: APIRouter, guard: params.Depends) -> None:
    calls = RunningCalls()

    @secured.post("/calls/stream", dependencies=[guard])
    async def call_stream(
        body: Call,
        request: Request,
        active: RuntimeDep,
        root: RootDep,
        call_id: Annotated[str | None, Header(alias=CALL_HEADER)] = None,
    ) -> StreamingResponse:
        _refuse_reserved(body)
        confined = confine(str(body.cwd), root)
        records = tuple(
            str(confine(path, confined, within="the project directory"))
            for path in body.policy.readonly_paths
        )
        policy = body.policy.model_copy(update={"readonly_paths": records})
        items = calls.track(
            call_id or uuid4().hex,
            active.surface().executor.stream(
                body.model_copy(update={"cwd": confined, "policy": policy})
            ),
        )

        async def first() -> str | ExecResult:
            return await anext(items)

        # Pulled first so a start failure maps to its status, not a truncated 200.
        try:
            head = await _until_disconnect(request, first())
        except StopAsyncIteration:
            raise TransportError(STREAM_NO_RESULT) from None
        except BaseException:
            await items.aclose()
            raise

        async def body_lines() -> AsyncGenerator[bytes]:
            async with contextlib.aclosing(items):
                try:
                    item: str | ExecResult = head
                    while True:
                        if isinstance(item, ExecResult):
                            yield _ndjson({"result": item.model_dump()})
                            return
                        yield _ndjson({"line": item})
                        item = await anext(items)
                except StopAsyncIteration:
                    yield _ndjson(
                        {
                            "error": ErrorBody(
                                error="TransportError",
                                detail=STREAM_NO_RESULT,
                            ).model_dump()
                        }
                    )
                except Exception as exc:
                    mapped = error_body(exc)
                    if mapped is None:
                        raise
                    if mapped[0] >= _SERVER_ERROR:
                        logger.warning(
                            "call stream failed: %s", mapped[1].error, exc_info=exc
                        )
                    yield _ndjson({"error": mapped[1].model_dump()})

        return StreamingResponse(body_lines(), media_type="application/x-ndjson")

    @secured.post("/calls/{call_id}/end", status_code=204)
    async def call_end(call_id: str) -> Response:
        await calls.wait_ended(call_id)
        return Response(status_code=204)


def _secured_router(settings: ExecHostSettings) -> APIRouter:
    secured = APIRouter()
    # Only work-starting routes refuse a runtime mismatch, reads and cleanup stay open.
    guard = Depends(runtime_dependency(settings.runtime))
    _job_routes(secured, guard)
    _call_routes(secured, guard)
    _env_routes(secured, guard)
    return secured


def create_app(
    settings: ExecHostSettings,
    *,
    shell: JobSurface | None = None,
    runtime: ExecRuntime | None = None,
) -> FastAPI:
    """Build the exec-host app, `shell` and `runtime` defaulting to built ones."""
    projects_root = Path(settings.projects_root).resolve()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        active_shell, active_runtime = shell, runtime
        host: VmHost | None = None
        if active_shell is None or active_runtime is None:
            built_shell, built_runtime, host = build_surfaces(settings)
            active_shell = active_shell or built_shell
            active_runtime = active_runtime or built_runtime
        app.state.shell = active_shell
        app.state.runtime = active_runtime
        app.state.projects_root = projects_root
        if host is not None:
            await host.start()
        try:
            await active_shell.start()
            try:
                if active_runtime is not None:
                    await active_runtime.start()
            except BaseException:
                await active_shell.stop()
                raise
            try:
                async with running_sweep(
                    settings, settings.runner_config(VmSettings())
                ):
                    yield
            finally:
                try:
                    if active_runtime is not None:
                        await active_runtime.stop()
                finally:
                    await active_shell.stop()
        finally:
            if host is not None:
                await host.stop()

    app = FastAPI(title="pypsa-app exec host", lifespan=lifespan)
    app.add_middleware(GuardMiddleware, secret=settings.secret)
    for cls in ERROR_STATUS:
        app.add_exception_handler(cls, _handle_runner_error)
    app.add_exception_handler(ClientGoneError, _handle_client_gone)

    @app.get("/health")
    async def health(backend: ShellDep) -> HealthResponse:
        return await backend.health()

    app.include_router(_secured_router(settings))
    return app
