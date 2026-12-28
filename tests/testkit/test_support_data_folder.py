"""The session's data folder: a temporary one everywhere, never the real one.

Each case runs a child pytest under its own home folder, so a miss lands there.
"""

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[2]

_CONFTEST = """
from tests.support.data_folder import (
    _data_folder_untouched,
    _data_folder_untouched_at_end,
    install_guard,
    isolate,
)

isolate()
install_guard()
"""

_REAL = """
import os
import sqlite3
import threading
from pathlib import Path

from platformdirs import user_data_dir

REAL = Path(user_data_dir("pypsa-app", "PyPSA"))
"""

_REPORT_MODULE = """
import os
import subprocess
import sys
from pathlib import Path

import pytest

CODE = "from pypsa_app.backend.settings import Settings; print(Settings().app.data_dir)"

@pytest.mark.parametrize("case", range(4))
def test_report(case):
    from pypsa_app.backend.settings import Settings

    own = Settings().app.data_dir
    child = subprocess.run(
        [sys.executable, "-c", CODE], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert Path(own).is_dir()
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    Path(os.environ["REPORT_DIR"], f"{worker}-{case}").write_text(f"{own}\\n{child}")
"""


@pytest.fixture
def child(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch):
    """Run a child session as a developer's shell would, outside any xdist worker."""
    home = pytester.mkdir("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("PYPSA_APP_APP_DATA_DIR", raising=False)
    pytester.makeconftest(_CONFTEST)

    def run(module: str, *args: str) -> pytest.RunResult:
        pytester.makepyfile(test_child=module)
        return pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)

    return run


@pytest.mark.parametrize("workers", [0, 2])
def test_every_process_of_a_session_shares_one_temporary_folder(
    child, pytester, monkeypatch, workers
) -> None:
    reports = pytester.mkdir("reports")
    monkeypatch.setenv("REPORT_DIR", str(reports))
    monkeypatch.setenv("PYPSA_APP_APP_DATA_DIR", str(pytester.path / "from-shell"))

    result = child(_REPORT_MODULE, "-n", str(workers))

    result.assert_outcomes(passed=4)
    seen = {path.name: path.read_text().splitlines() for path in reports.iterdir()}
    assert len({name.split("-")[0] for name in seen}) == max(workers, 1)
    folders = {folder for pair in seen.values() for folder in pair}
    assert len(folders) == 1
    folder = Path(folders.pop())
    assert folder.name.startswith("pypsa-app-data-")
    assert not folder.exists()


@pytest.mark.parametrize(
    "access",
    [
        "REAL.mkdir(parents=True)",
        "REAL.parent.mkdir(parents=True); os.mkdir(os.fsencode(REAL))",
        "open(REAL / 'file', 'w')",
        "os.listdir(REAL)",
        "sqlite3.connect(REAL / 'pypsa-app.db')",
        "sqlite3.connect(REAL.as_uri() + '/pypsa-app.db?mode=rwc', uri=True)",
        "Path('own').mkdir(); os.rename('own', REAL)",
    ],
    ids=["mkdir", "mkdir-bytes", "open", "listdir", "sqlite", "sqlite-uri", "rename"],
)
def test_reaching_the_real_folder_fails_the_test(child, pytester, access) -> None:
    body = f"""
def test_access():
    try:
        {access}
    except Exception:
        pass

def test_next():
    pass

def test_folder_is_missing():
    assert not REAL.exists()
"""
    result = child(_REAL + body)

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.assert_outcomes(passed=2, failed=1, errors=1)
    result.stdout.fnmatch_lines(["*real app folder*PYPSA_APP_APP_DATA_DIR*"])


def test_reaching_it_from_a_thread_fails_the_test(child) -> None:
    body = """
def test_access():
    thread = threading.Thread(target=REAL.mkdir, kwargs={"parents": True})
    thread.start()
    thread.join()

def test_folder_is_missing():
    assert not REAL.exists()
"""
    result = child(_REAL + body)

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.assert_outcomes(passed=2, errors=1)


@pytest.mark.parametrize("workers", [0, 1])
def test_reaching_it_after_the_last_test_fails_the_session(child, workers) -> None:
    body = """
import pytest

@pytest.fixture(scope="session")
def service():
    yield
    thread = threading.Thread(target=REAL.mkdir, kwargs={"parents": True})
    thread.start()
    thread.join()

def test_last(service):
    pass
"""
    result = child(_REAL + body, "-n", str(workers))

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    result.assert_outcomes(passed=1, errors=1)


def test_the_path_and_a_sibling_folder_stay_usable(child) -> None:
    body = """
def test_path():
    from pypsa_app.backend.settings.meta import field_default

    assert field_default("app.data_dir", "local") == str(REAL)

def test_sibling():
    sibling = REAL.with_name("pypsa-app-other")
    sibling.mkdir(parents=True)
    (sibling / "file").write_text("")
    sqlite3.connect((sibling / "x.db").as_uri(), uri=True).close()
"""
    child(_REAL + body).assert_outcomes(passed=2)
