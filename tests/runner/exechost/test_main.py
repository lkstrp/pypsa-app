"""The exec host says which extra it lacks, before it serves."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.support.procs import run_without

if TYPE_CHECKING:
    from pathlib import Path


START = "import runpy\nrunpy.run_module('runner.exechost', run_name='__main__')\n"
SECRET = {"EXEC_HOST_SECRET": "s" * 16}


def test_without_microsandbox_it_exits_with_one_line_naming_the_extra(
    tmp_path: Path,
) -> None:
    result = run_without(("microsandbox",), START, tmp_path, SECRET)

    assert result.returncode == 1, result.stderr
    [line] = result.stderr.strip().splitlines()
    assert "microsandbox" in line
    assert "uv sync --extra server" in line
    assert "pip install 'pypsa-app[server]'" in line


def test_another_missing_module_is_raised_as_it_is(tmp_path: Path) -> None:
    result = run_without(("starlette",), START, tmp_path, SECRET)

    assert "Traceback" in result.stderr
    assert "ModuleNotFoundError: import of starlette halted" in result.stderr
    assert "--extra server" not in result.stderr
