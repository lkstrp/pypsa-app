"""A refused JSON value is reported once, however deep the refused part sits."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.settings import SettingWrite


def test_a_nested_refusal_is_one_error() -> None:
    value: object = "x" * 32_001
    for _ in range(50):
        value = [value]

    with pytest.raises(ValidationError) as refused:
        SettingWrite(value=value)

    assert refused.value.error_count() == 1
