"""A conversion runs in a child process, under limits and without the app's secrets."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.process.command import physical_memory
from pypsa_app.backend.workdir.conversion import (
    CHILD_COMMAND,
    CHILD_ENV,
    conversion_memory_limit,
    convert_to_record,
)
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    ConversionRequest,
    ConversionStamp,
)
from recordstats import set_record_pin_dir
from tests.support.conversion_children import stub_child
from tests.support.fifo import call_without_blocking
from tests.support.settings import settings_override

# What the platform or Python adds to a child's environment by itself.
_ADDED_ENV = {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}


def _convert(tmp_path: Path, behaviour: str) -> None:
    """Convert `study.nc` with a stub child."""
    source = tmp_path / "study.nc"
    source.write_bytes(b"network")
    convert_to_record(
        source,
        tmp_path / "study.record",
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path="study.nc",
        run_id=None,
        display_name="study.nc",
        replace=True,
        currency=None,
        command=stub_child(behaviour),
    )


def _assert_nothing_left(tmp_path: Path) -> None:
    assert not (tmp_path / "study.record").exists()
    assert list((tmp_path / "staging").iterdir()) == []
    assert not Path((tmp_path / "child-cwd").read_text()).exists()


def test_a_killed_child_is_a_final_error_and_leaves_nothing(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError) as excinfo:
        _convert(tmp_path, "killed_halfway")

    assert excinfo.value.detail == (
        "the conversion of study.nc stopped unexpectedly, the file may be damaged "
        "or need more memory than was free"
    )
    _assert_nothing_left(tmp_path)


def test_a_child_somebody_stopped_is_retried(tmp_path: Path) -> None:
    with pytest.raises(UnavailableError):
        _convert(tmp_path, "terminated")
    _assert_nothing_left(tmp_path)


def test_a_record_with_another_stamp_is_not_published(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="stopped unexpectedly"):
        _convert(tmp_path, "ok_with_another_stamp")
    _assert_nothing_left(tmp_path)


def test_a_child_above_the_memory_limit_says_the_file_is_too_large(
    tmp_path: Path,
) -> None:
    settings_override(networks={"conversion_memory_mb": 150})

    with pytest.raises(UnprocessableError) as excinfo:
        _convert(tmp_path, "hold_memory")

    assert excinfo.value.detail == (
        "study.nc needs more than the 0.146 GB of memory a conversion may use. "
        "The file is too large, not damaged."
    )
    _assert_nothing_left(tmp_path)


def test_the_child_gets_no_secret_of_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "PYPSA_APP_DB_URL",
        "DATABASE_URL",
        "PYPSA_APP_LLM_API_KEY",
        "PYPSA_APP_STORAGE_ACCESS_KEY_ID",
        "PYPSA_APP_STORAGE_SECRET_ACCESS_KEY",
        "AWS_SECRET_ACCESS_KEY",
    ):
        monkeypatch.setenv(name, "secret")

    # The stub's answer is the names of its variables.
    with pytest.raises(UnprocessableError) as excinfo:
        _convert(tmp_path, "list_env")

    names = set(excinfo.value.detail.split(","))
    assert "PATH" in names
    assert names <= set(CHILD_ENV) | _ADDED_ENV


def test_the_child_reads_no_env_file_above_the_pin_dir(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PYPSA_APP_FAKE_PASSWORD=hunter2\n")
    set_record_pin_dir(lambda: tmp_path / "pins")

    # The stub's answer is the names of its variables, after the real child's imports.
    with pytest.raises(UnprocessableError) as excinfo:
        _convert(tmp_path, "list_env_after_import")

    assert "PYPSA_APP_FAKE_PASSWORD" not in excinfo.value.detail.split(",")


def test_the_child_module_loads_no_settings_and_no_database() -> None:
    code = (
        "import sys, pypsa_app.backend.workdir.conversion_child\n"
        "loaded = [m for m in ('pypsa_app.backend.settings', "
        "'pypsa_app.backend.database') if m in sys.modules]\n"
        "print(loaded)"
    )

    result = subprocess.run(
        [sys.executable, "-P", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "[]"


def test_the_child_ends_when_its_stdin_closes(tmp_path: Path) -> None:
    n = pypsa.Network(name="study")
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b")
    n.export_to_netcdf(tmp_path / "study.nc")
    request = ConversionRequest(
        source=tmp_path / "study.nc",
        display_name="study.nc",
        staged=tmp_path / "staged",
        scratch=tmp_path,
        stamp=ConversionStamp(format=RECORD_FORMAT, name="", origin="converted"),
    )

    # `input` closes the pipe right after the request, as a dying parent does.
    result = subprocess.run(
        CHILD_COMMAND,
        cwd=tmp_path,
        input=json.dumps(request.model_dump(mode="json")) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stderr
    assert not (tmp_path / "result.json").exists()
    assert not (tmp_path / "staged").exists()


def test_a_folder_swapped_for_a_link_is_not_converted(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    n = pypsa.Network(name="study")
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b")
    n.export_to_netcdf(outside / "study.nc")
    # The swap comes after the caller resolved the source.
    (tmp_path / "results").symlink_to(outside)

    with pytest.raises(UnprocessableError):
        convert_to_record(
            tmp_path / "results" / "study.nc",
            tmp_path / "study.record",
            staging_root=tmp_path / "staging",
            origin="converted",
            source_path="results/study.nc",
            run_id=None,
            display_name="study.nc",
            replace=True,
            currency=None,
        )

    assert not (tmp_path / "study.record").exists()


def test_a_fifo_source_is_refused_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "study.nc"
    os.mkfifo(fifo)

    with pytest.raises(UnprocessableError, match=r"study\.nc could not be read"):
        call_without_blocking(
            fifo,
            lambda: convert_to_record(
                fifo,
                tmp_path / "study.record",
                staging_root=tmp_path / "staging",
                origin="converted",
                source_path="study.nc",
                run_id=None,
                display_name="study.nc",
                replace=True,
                currency=None,
            ),
        )

    assert not (tmp_path / "study.record").exists()


def test_an_unset_memory_limit_is_8_gb_or_half_of_the_machine() -> None:
    assert conversion_memory_limit() == min(8 << 30, physical_memory() // 2)


def test_a_set_memory_limit_counts_as_it_is() -> None:
    settings_override(networks={"conversion_memory_mb": 1 << 22})

    assert conversion_memory_limit() == (1 << 22) << 20
