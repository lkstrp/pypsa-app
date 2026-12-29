"""The shared text cut and list cap of the assistant's tool results."""

from pypsa_app.backend.agent.output import capped, cut


def test_text_at_the_limit_is_unchanged():
    assert cut("abcde", 5) == "abcde"


def test_text_over_the_limit_ends_in_an_ellipsis_within_the_limit():
    assert cut("abcdef", 5) == "abcd…"


def test_a_non_string_value_is_converted_before_the_cut():
    assert cut(1234567, 4) == "123…"


def test_a_list_at_the_cap_keeps_every_row_and_has_no_note():
    result = capped(["a", "b"], 2, noun="rows", hint="Narrow the query.")

    assert result.rows == ["a", "b"]
    assert result.total == 2
    assert result.hidden == 0
    assert result.note == ""


def test_a_list_over_the_cap_reports_the_total_and_the_first_rows():
    result = capped(("a", "b", "c"), 2, noun="rows")

    assert result.rows == ["a", "b"]
    assert result.total == 3
    assert result.hidden == 1
    assert result.note == "Showing the first 2 of 3 rows."


def test_the_hint_follows_the_note():
    result = capped(["a", "b"], 1, noun="files", hint="Pass a folder.")

    assert result.note == "Showing the first 1 of 2 files. Pass a folder."
