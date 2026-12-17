import uuid
from types import SimpleNamespace

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.assistant.turn_input import _view


def test_a_pre_stage_prompt_context_refuses_the_turn() -> None:
    # A prompt saved before the stage change: focused was a tab object.
    row = SimpleNamespace(
        context={"focused": {"kind": "report", "id": "x"}, "open": []}
    )
    with pytest.raises(UnprocessableError, match="stage"):
        _view(None, uuid.uuid4(), row)  # type: ignore[arg-type]
