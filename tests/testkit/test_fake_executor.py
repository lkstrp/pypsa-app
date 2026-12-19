"""`RecordingExecutor` records the whole `Call` and streams lines then a result;
`RaisingExecutor` and `BusyExecutor` raise before streaming."""

from __future__ import annotations

from pathlib import Path

import pytest

from runner._errors import VmBusyError
from runner.calls._call import Call, ExecResult
from runner.calls._policy import MountPolicy
from tests.support.fakes.executor import (
    BusyExecutor,
    RaisingExecutor,
    RecordingExecutor,
)


def _call() -> Call:
    return Call(
        argv=["pixi", "run"],
        cwd=Path("/work"),
        timeout=7,
        output_cap=100,
        job="tool",
        stdin="x",
        policy=MountPolicy(workdir_readonly=True),
    )


async def test_records_the_call_and_streams_lines_then_result() -> None:
    result = ExecResult(
        stdout="", stderr="e", exit_code=3, truncated=False, timed_out=False
    )
    ran: list[bool] = []
    ex = RecordingExecutor(
        result=result, lines=["a", "b"], on_run=lambda: ran.append(True)
    )
    call = _call()

    items = [item async for item in ex.stream(call)]

    assert ex.pixi == "pixi"
    assert items == ["a", "b", result]
    assert ex.calls == [call]
    assert ran == [True]


async def test_default_result_is_a_clean_success() -> None:
    ex = RecordingExecutor()

    items = [item async for item in ex.stream(_call())]

    assert items == [
        ExecResult(stdout="", stderr="", exit_code=0, truncated=False, timed_out=False)
    ]


async def test_busy_executor_raises_vm_busy() -> None:
    with pytest.raises(VmBusyError):
        _ = [item async for item in BusyExecutor().stream(_call())]


async def test_raising_executor_raises_the_given_error() -> None:
    exc = RuntimeError("exec-host runtime mismatch")
    ex = RaisingExecutor(exc)

    with pytest.raises(RuntimeError) as raised:
        _ = [item async for item in ex.stream(_call())]

    assert raised.value is exc
    assert ex.pixi == "pixi"
