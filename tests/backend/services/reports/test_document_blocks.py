import time

import pytest

from pypsa_app.backend.services.reports.document import _has_block


@pytest.mark.parametrize(
    ("text", "block", "expected"),
    [
        ("", "", True),
        ("a\n\n::chart\n\n\nb", "::chart", True),
        ("# Introduction\n\nResults follow.", "Intro", False),
        ("a\n  \n  ::chart  \n\nb", "::chart", True),
        ("a\n\nb\n\nc", "b\n\nc", True),
        ("a\n\nb\n\nc", "a\n\nc", False),
        ("ab\n\nc", "b", False),
        ("a\nb", "b", False),
    ],
)
def test_has_block(text: str, block: str, *, expected: bool) -> None:
    assert _has_block(text, block) is expected


def test_has_block_is_linear_on_long_blank_runs() -> None:
    text = "a" + "\n" * 200_000 + "b"

    start = time.perf_counter()
    assert _has_block(text, "x") is False
    assert time.perf_counter() - start < 1
