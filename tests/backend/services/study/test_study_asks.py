"""The rules a question draft and the answers to a batch must meet."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import AskPart
from pypsa_app.backend.schemas.questions import (
    NumberDraft,
    NumberField,
    NumberPreset,
    QuestionAnswer,
)
from pypsa_app.backend.services.study.asks import (
    BatchError,
    answer_parts,
    place_batch,
)

_OPTIONS = [{"value": "highs", "label": "HiGHS"}, {"value": "gurobi", "label": "G"}]
_BATCH = AskPart.model_validate(
    {
        "type": "ask",
        "questions": [
            {
                "id": "q-solver",
                "kind": "choice",
                "key": "solver",
                "question": "Which solver?",
                "options": _OPTIONS,
            },
            {
                "id": "q-tried",
                "kind": "choice",
                "key": "tried",
                "question": "Which ones did you try?",
                "multiple": True,
                "options": _OPTIONS,
            },
            {
                "id": "q-horizon",
                "kind": "number",
                "key": "horizon",
                "question": "How long?",
                "fields": [{"name": "years", "label": "Years"}],
            },
            {
                "id": "q-target",
                "kind": "number",
                "key": "target",
                "question": "How much?",
            },
        ],
    }
)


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


def test_a_number_asks_no_more_fields_than_an_answer_holds() -> None:
    fields = [NumberField(name=f"f{i}", label="F") for i in range(21)]
    draft = NumberDraft(kind="number", key="wacc", question="Which?", fields=fields)

    with pytest.raises(BatchError, match="wacc: a number has at most 20 fields"):
        place_batch([draft], None, numbered=False)


@pytest.mark.parametrize(
    ("answers", "refusal"),
    [
        ([("q-nope", ["highs"])], "unknown question 'q-nope'"),
        ([("q-solver", ["highs"]), ("q-solver", ["gurobi"])], "answered twice"),
        ([("q-solver", ["highs", "gurobi"])], "solver: pick one option"),
        ([("q-solver", ["  "])], "solver: an answer cannot be empty"),
        ([("q-solver", [""])], "solver: an answer cannot be empty"),
        ([("q-tried", ["cbc", "scip"])], "tried: give at most one answer that is not"),
        ([("q-horizon", ["years=lots"])], "horizon: 'lots' is not a number"),
        ([("q-horizon", ["days=3"])], "horizon: 'days=3' is not name=<number>"),
        ([("q-horizon", ["years=1", "years=2"])], "horizon: 'years' is given twice"),
        ([("q-target", ["1", "2"])], "target: give one number"),
        ([("q-solver", [])], "answer at least one question"),
    ],
)
def test_a_bad_answer_is_refused(
    answers: list[tuple[str, list[str]]], refusal: str
) -> None:
    given = [QuestionAnswer(question_id=q, values=values) for q, values in answers]

    with pytest.raises(UnprocessableError) as refused:
        answer_parts(_BATCH, given, "  ")

    assert refusal in refused.value.detail
