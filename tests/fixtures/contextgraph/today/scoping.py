from collections.abc import Mapping

from contextgraph import Fields, Interactive, Next, Spawn

REQUIRED = ("horizon", "region", "scenario")


class Topic(Fields):
    topic: str


def specs_settled(scope: Mapping[str, object]) -> bool:
    specs = scope.get("specs")
    return isinstance(specs, dict) and all(key in specs for key in REQUIRED)


def settle_spec(key: str, value: str) -> None: ...


def drop_spec(key: str) -> None: ...


node = Interactive(
    id="scoping",
    entry=True,
    accepts=Topic,
    writes=("specs",),
    tools=(settle_spec, drop_spec),
    next=(Next("bundle", when=specs_settled),),
    spawn=(Spawn("workflow_clone", blocking=False),),
)
