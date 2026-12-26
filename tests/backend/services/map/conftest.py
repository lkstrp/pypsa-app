"""Fixtures for the map source tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.backend.services.map.helpers import _catalog_network, solved_dispatch
from tests.recordstats.fixtures import stats_fixtures
from tests.support.record_copies import template

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["stats_fixtures"]


@pytest.fixture
def record_path() -> Path:
    """The catalog network's record, shared by every test, so only read it."""
    return template(_catalog_network)[1]


@pytest.fixture
def dispatch_record_path() -> Path:
    """The solved dispatch network's record, only read too."""
    return template(solved_dispatch)[1]
