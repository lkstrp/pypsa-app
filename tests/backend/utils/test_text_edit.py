import pytest

from pypsa_app.backend.utils.text_edit import Ambiguous, NotFound, replace_once


@pytest.mark.parametrize(
    ("text", "old", "expected"),
    [
        ("alpha beta gamma", "beta", "alpha Z gamma"),
        ("alpha beta", "missing", NotFound()),
        ("beta beta", "beta", Ambiguous(2)),
        ("a x a x a", "a", Ambiguous(3)),
        ("aaa", "aa", Ambiguous(2)),
        ("x\n\n\ny", "\n\n", Ambiguous(2)),
        ("-----", "----", Ambiguous(2)),
        ("|---|---|", "|---|", Ambiguous(2)),
        ("", "", "Z"),
        ("abc", "", Ambiguous(4)),
    ],
)
def test_replace_once(text: str, old: str, expected: object) -> None:
    assert replace_once(text, old, "Z") == expected


def test_replace_once_stays_linear_on_repetitive_text() -> None:
    assert replace_once("a" * 2_000_000, "a" * 1000 + "b", "Z") == NotFound()
