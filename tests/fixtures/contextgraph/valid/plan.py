from contextgraph import Fields, Interactive, Next, Spawn


class Accepts(Fields):
    study_type: str


def search_datasets(query: str) -> list[str]:
    return [query]


node = Interactive(
    id="plan",
    accepts=Accepts,
    reads=("study_type",),
    writes=("plan",),
    tools=(search_datasets,),
    next=(Next("home"),),
    spawn=(Spawn("run", blocking=True),),
)
