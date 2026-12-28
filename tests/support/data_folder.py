"""Keeps a test session out of the developer's real app folder."""

import atexit
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest
from platformdirs import user_data_dir

DATA_DIR_ENV = "PYPSA_APP_APP_DATA_DIR"

# Audit events that reach a path, with how many leading arguments are paths.
_PATH_ARGS = {
    "open": 1,
    "os.mkdir": 1,
    "os.rename": 2,
    "os.link": 2,
    "os.symlink": 2,
    "os.remove": 1,
    "os.rmdir": 1,
    "os.listdir": 1,
    "os.scandir": 1,
    "sqlite3.connect": 1,
}

_hits: list[str] = []


def isolate() -> None:
    """Point the session's data folder at a temporary one, removed at exit.

    An xdist worker keeps the folder it inherits, which the controller deletes.
    """
    if "PYTEST_XDIST_WORKER" in os.environ:
        return
    folder = tempfile.mkdtemp(prefix="pypsa-app-data-")
    os.environ[DATA_DIR_ENV] = folder
    atexit.register(shutil.rmtree, folder, ignore_errors=True)


def install_guard() -> None:
    """Fail whatever opens or changes something under the real app folder.

    Computing its path stays allowed, since the settings page displays it.
    """
    real = user_data_dir("pypsa-app", "PyPSA")
    roots = {real, os.path.realpath(real)}
    below = tuple(root + os.sep for root in roots)

    def guard(event: str, args: tuple[Any, ...]) -> None:
        count = _PATH_ARGS.get(event)
        if count is None:
            return
        for arg in args[:count]:
            path = _absolute(arg, uri=event == "sqlite3.connect")
            if path is not None and (path in roots or path.startswith(below)):
                _hits.append(path)
                pytest.fail(_message([path]))

    sys.addaudithook(guard)


def take_hits() -> list[str]:
    """Return the real paths reached since the last call, and forget them."""
    hits = _hits.copy()
    _hits.clear()
    return hits


@pytest.fixture(autouse=True)
def _data_folder_untouched() -> Iterator[None]:
    """Fail a test whose hit was swallowed, such as one on a background thread."""
    yield
    _fail_on_hits()


@pytest.fixture(autouse=True, scope="session")
def _data_folder_untouched_at_end() -> Iterator[None]:
    """Report a hit swallowed while the last module and session fixtures tear down."""
    yield
    _fail_on_hits()


def _fail_on_hits() -> None:
    hits = take_hits()
    if hits:
        pytest.fail(_message(hits))


def _absolute(arg: Any, *, uri: bool) -> str | None:
    """Return the absolute path an audited argument names, None when it names none."""
    if not isinstance(arg, str | bytes | os.PathLike):
        return None
    path = os.fsdecode(arg)
    if uri and path.startswith("file:"):
        path = unquote(urlsplit(path).path)
    try:
        # `Path.resolve` would stat every component of every path the suite opens.
        return os.path.abspath(path)  # noqa: PTH100
    except FileNotFoundError:  # a relative path in a deleted working directory
        return None


def _message(paths: list[str]) -> str:
    return (
        f"test reached the real app folder: {', '.join(paths)}. "
        f"Keep {DATA_DIR_ENV} set or pass `app.data_dir`."
    )
