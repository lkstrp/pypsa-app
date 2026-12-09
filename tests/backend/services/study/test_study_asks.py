"""place_batch: the rules a question draft must meet."""

import pytest

from pypsa_app.backend.schemas.questions import NumberDraft, NumberPreset
from pypsa_app.backend.services.study.asks import BatchError, place_batch


def _number(defaults: list[bool]) -> NumberDraft:
    presets = [
        NumberPreset(value=float(i), default=default)
        for i, default in enumerate(defaults)
    ]
    return NumberDraft(kind="number", key="wacc", question="Which?", presets=presets)


def test_a_number_carries_its_default_preset_onto_the_card() -> None:
    part = place_batch([_number([False, True])], None, numbered=False)

    (question,) = part.questions
    assert [preset.default for preset in question.presets] == [False, True]


def test_a_number_has_at_most_one_default_preset() -> None:
    with pytest.raises(BatchError, match="wacc: a number has at most one default"):
        place_batch([_number([True, True])], None, numbered=False)
