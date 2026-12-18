"""What a condition or a tool sees of one step: a read-only view."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import JsonValue


class CallStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class CallView:
    """The newest call to one callee, as the step sees it."""

    handle: str
    status: CallStatus
    fields: Mapping[str, JsonValue]
    """The report fields when the call is done, else empty."""


@dataclass(frozen=True)
class StepView:
    """A step's received fields, the values its tools recorded and its calls."""

    received: Mapping[str, JsonValue]
    values: Mapping[str, JsonValue]
    calls: Mapping[str, CallView]
    """Keyed by the callee's node id."""
