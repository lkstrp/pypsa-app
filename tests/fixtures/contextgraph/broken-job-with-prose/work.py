from contextgraph import Fields, Job


class Done(Fields):
    ok: bool


node = Job(id="work", report=Done)
