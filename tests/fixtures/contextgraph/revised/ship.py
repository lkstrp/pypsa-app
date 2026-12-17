from _conditions import reads_undeclared

from contextgraph import Interactive, Next

node = Interactive(
    id="ship",
    next=(Next("home", when=reads_undeclared),),
)
