from contextgraph import Interactive, Next

node = Interactive(
    id="home",
    entry=True,
    facts=("Bundle-Hash",),
    next=(Next("home"),),
)
