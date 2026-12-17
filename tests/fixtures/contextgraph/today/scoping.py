from _conditions import specs_settled

from contextgraph import Fields, Interactive, Next, Spawn


class Topic(Fields):
    topic: str


def settle_spec(key: str, value: str) -> None: ...


def drop_spec(key: str) -> None: ...


node = Interactive(
    id="scoping",
    accepts=Topic,
    writes=("specs",),
    tools=(settle_spec, drop_spec),
    next=(Next("bundle", when=specs_settled),),
    spawn=(Spawn("workflow_clone", blocking=False, into={"path": "checkout"}),),
)
