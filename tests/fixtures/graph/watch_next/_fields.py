from contextgraph import Fields, Handle


class Done(Fields):
    monitor_id: str


class Brief(Fields):
    monitor_id: str


class Many(Fields):
    topic: str | None = None
    watches: tuple[Handle[Done], ...] = ()


class One(Fields):
    latest: Handle[Done] | None = None
