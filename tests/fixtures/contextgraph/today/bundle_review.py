from _reports import ReviewResult

from contextgraph import Autonomous, Fields


class Accepts(Fields):
    bundle_hash: str


def read_bundle(path: str) -> None: ...


node = Autonomous(
    id="bundle_review", accepts=Accepts, report=ReviewResult, tools=(read_bundle,)
)
