from collections.abc import Mapping

from contextgraph import Facts


def specs_settled(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("specs") == "settled"


def is_ready(scope: Mapping[str, object], facts: Facts) -> bool:
    return facts["ready"] is True


def reads_undeclared(scope: Mapping[str, object], facts: Facts) -> bool:
    return facts["secret"] is True


def verified(scope: Mapping[str, object], facts: Facts) -> bool:
    return scope.get("verdict") == "ok"
