"""Size limits of request bodies, shared so a kind of text has one size everywhere."""

import json
from typing import Annotated, Any, TypeVar

from pydantic import AfterValidator, BeforeValidator, Field

NAME_MAX = 255
# A description or a caption.
NOTE_MAX = 4_000
MESSAGE_MAX = 32_000
DOCUMENT_TEXT_MAX = 200_000
PATH_MAX = 512
LIST_MAX = 100

# A max_length a field adds to these is silently ignored, so spell out the type
# where the number differs.
Name = Annotated[str, Field(max_length=NAME_MAX)]
Note = Annotated[str, Field(max_length=NOTE_MAX)]
MessageText = Annotated[str, Field(max_length=MESSAGE_MAX)]
DocumentText = Annotated[str, Field(max_length=DOCUMENT_TEXT_MAX)]
PathText = Annotated[str, Field(max_length=PATH_MAX)]

T = TypeVar("T")
Items = Annotated[list[T], Field(max_length=LIST_MAX)]


def json_bytes(value: Any) -> int:
    """Return the size of ``value`` as compact UTF-8 JSON."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return len(text.encode("utf-8"))


def json_object(max_bytes: int) -> tuple[Any, ...]:
    """Build the limits of a free-form JSON object, bounded whole as it is untyped.

    Unpack them into the type: ``Annotated[dict[Name, Any], *json_object(n)]``.
    """

    def check(value: dict[str, Any]) -> dict[str, Any]:
        if json_bytes(value) > max_bytes:
            msg = f"must be at most {max_bytes} bytes as JSON"
            raise ValueError(msg)
        return value

    return (
        Field(max_length=LIST_MAX, json_schema_extra={"x-max-bytes": max_bytes}),
        AfterValidator(check),
    )


def cut_to(n: int) -> tuple[Any, ...]:
    """Build the limits of a string cut to ``n`` characters rather than refused.

    Unpack them into the type: ``Annotated[str, *cut_to(n)]``.
    """

    def cut(value: Any) -> Any:
        return value[:n] if isinstance(value, str) else value

    # max_length never trips, it is there so the schema shows the limit.
    return Field(max_length=n), BeforeValidator(cut)
