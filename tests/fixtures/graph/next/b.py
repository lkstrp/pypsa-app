from _fields import BFields

from contextgraph import Interactive, Next

node = Interactive(
    id="b",
    title="Second",
    next=(Next("b"),),
    accepts=BFields,
    description="Move on to the second node with a topic.",
)
