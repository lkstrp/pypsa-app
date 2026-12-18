from contextgraph import Fields


class StudyResult(Fields):
    verdict: str
    run_id: str


class ReviewResult(Fields):
    bundle_hash: str
    blocking_findings: int


class RunResult(Fields):
    run_id: str
    verdict: str


class AdhocResult(Fields):
    run_id: str
    status: str


class Checkout(Fields):
    path: str


class Diagnosis(Fields):
    cause: str
    fix: str
