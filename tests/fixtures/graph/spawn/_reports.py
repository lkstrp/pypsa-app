from contextgraph import Fields


class Brief(Fields):
    topic: str
    depth: int = 1


class Answer(Fields):
    answer: str
    sources: tuple[str, ...] = ()
