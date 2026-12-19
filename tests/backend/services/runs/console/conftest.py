"""Fixtures shared by the console package's tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.bucket.client import Bucket


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)
