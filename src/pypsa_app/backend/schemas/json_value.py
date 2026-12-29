"""The JSON value type shared by the settings, chart and specs schemas."""

from typing import Annotated, Any

from pydantic import Field, ValidationError, ValidatorFunctionWrapHandler, WrapValidator

from pypsa_app.backend.schemas.limits import MESSAGE_MAX, NAME_MAX, MessageText, Name

# Above LIST_MAX, as a chart option or a setting can hold long data.
_ITEMS_MAX = 1_000


def _refuse_once(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    """Report one error per value.

    The union reports one per branch at every nesting level, each echoing its input.
    """
    try:
        return handler(value)
    except ValidationError:
        msg = (
            f"must be JSON with at most {MESSAGE_MAX} characters per text, "
            f"{NAME_MAX} per key and {_ITEMS_MAX} items per list or object"
        )
        raise ValueError(msg) from None


type JsonValue = Annotated[
    MessageText
    | int
    | float
    | bool
    | Annotated[list[JsonValue], Field(max_length=_ITEMS_MAX)]
    | Annotated[dict[Name, JsonValue], Field(max_length=_ITEMS_MAX)]
    | None,
    WrapValidator(_refuse_once),
]
"""Any JSON value, spelled out because OpenAI refuses the untyped `{}` schema."""
