"""The first list of figures of a network, with nothing about it cached."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.charts import profile
from recordstats import clear_record_cache
from tests.support.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.benchmark

REPEAT = 5


def _forget_record() -> None:
    clear_record_cache()
    profile._cached.cache_clear()


def test_first_list(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    check_budget(
        measure(
            f"catalogue.first.{scale}",
            lambda: profile.network_catalogue(path, "n"),
            setup=_forget_record,
            repeat=REPEAT,
        )
    )
