"""Names and paths some file systems refuse."""

from __future__ import annotations

import contextlib
import errno
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator


@contextlib.contextmanager
def skip_if_name_refused() -> Generator[None]:
    """Skip the test when the body's name is not UTF-8 or too long, as on macOS."""
    try:
        yield
    except OSError as exc:
        if exc.errno not in (errno.EILSEQ, errno.ENAMETOOLONG):
            raise
        pytest.skip(f"the file system refuses the name: {exc.strerror}")
