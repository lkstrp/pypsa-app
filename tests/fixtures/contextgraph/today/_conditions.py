from collections.abc import Mapping

from contextgraph import Facts

REQUIRED = ("horizon", "region", "scenario")
MAX_ATTEMPTS = 2


def specs_settled(scope: Mapping[str, object], facts: Facts) -> bool:
    specs = scope.get("specs")
    return isinstance(specs, dict) and all(key in specs for key in REQUIRED)


def specs_unsettled(scope: Mapping[str, object], facts: Facts) -> bool:
    return not specs_settled(scope, facts)
