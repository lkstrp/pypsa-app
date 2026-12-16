from contextgraph import Autonomous, Fields


class Accepts(Fields):
    bundle_hash: str


class Report(Fields):
    bundle_hash: str
    blocking_findings: int


def read_bundle(path: str) -> None: ...


node = Autonomous(
    id="bundle_review", accepts=Accepts, report=Report, tools=(read_bundle,)
)
