from contextgraph import Interactive, Next


def _never(view, facts) -> bool:
    return False


node = Interactive(
    id="a",
    entry=True,
    next=(Next("b"), Next("a", when=_never)),
    description="Stay on the first node.",
)
