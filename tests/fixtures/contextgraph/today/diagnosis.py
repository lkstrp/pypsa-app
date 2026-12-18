from _reports import Diagnosis

from contextgraph import Autonomous, Fields


class Accepts(Fields):
    run_id: str


def read_logs(run_id: str) -> None: ...


def edit_file(path: str, content: str) -> None: ...


node = Autonomous(
    id="diagnosis", accepts=Accepts, report=Diagnosis, tools=(read_logs, edit_file)
)
