"""Carriers as a chart letters them, for the words a merge compares.

The rules of `carrier_names.json`, a copy of the client's
`frontend/app/src/lib/registry/carrier-names.json` (a test keeps the two
equal) that `carriers.ts::displayName` applies to every chart. Ids in queries
and payloads stay raw.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Final, NamedTuple

__all__ = ["TABLE", "display_name"]

TABLE: Final = Path(__file__).with_name("carrier_names.json")
# pypsa's own name for a carrier a component left unnamed, which the client
# letters without the suffix too.
_CARRIER_SUFFIX: Final = "-Carrier"


class _Rule(NamedTuple):
    pattern: re.Pattern[str]
    to: str
    dimension: str | None


@cache
def _rules() -> tuple[_Rule, ...]:
    out = []
    for rule in json.loads(TABLE.read_text(encoding="utf-8"))["rules"]:
        phrase = re.escape(rule["from"])
        dimension = rule.get("dimension")
        # a rule with a dimension matches the whole name; the others whole words
        body = f"^{phrase}$" if dimension else rf"(?<![^\W_]){phrase}(?![^\W_])"
        out.append(_Rule(re.compile(body, re.IGNORECASE), rule["to"], dimension))
    return tuple(out)


def display_name(name: str, dimension: str = "carrier") -> str:
    """Return `name` without the `-Carrier` suffix.

    It is rewritten by the rules of `dimension`, its first letter upper-cased.
    """
    shown = name.strip().removesuffix(_CARRIER_SUFFIX)
    for rule in _rules():
        if rule.dimension is None or rule.dimension == dimension:
            # the name is literal text, not a template with group references
            shown = rule.pattern.sub(rule.to.replace("\\", r"\\"), shown)
    return shown[:1].upper() + shown[1:]
