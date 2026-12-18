from _conditions import specs_settled
from _reports import Checkout

from contextgraph import Fields, Handle, Interactive, Next, Spawn


class ScopingIn(Fields):
    topic: str
    specs: dict[str, str] | None = None
    attempts: int = 0
    clone: Handle[Checkout] | None = None


def settle_spec(key: str, value: str) -> None: ...


def drop_spec(key: str) -> None: ...


node = Interactive(
    id="scoping",
    accepts=ScopingIn,
    writes=("specs",),
    tools=(settle_spec, drop_spec),
    next=(Next("bundle", when=specs_settled),),
    spawn=(Spawn("workflow_clone", blocking=False, report=Checkout),),
)
