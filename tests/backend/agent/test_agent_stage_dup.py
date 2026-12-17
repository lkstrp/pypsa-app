import pytest

from pypsa_app.backend.schemas.agent import (
    StagePane,
    StageSplit,
    StageSurface,
    StageTab,
)
from pypsa_app.backend.services.assistant.stage import (
    PaneSpec,
    SplitSpec,
    StageError,
    StagePlan,
)

RUN_A = "4f2a0000-0000-4000-8000-000000000001"
LIB = StageSurface(kind="library", id="library")
RUN = StageSurface(kind="run", id=RUN_A)
NET = StageSurface(kind="network", id="n.nc")


def _pane(*tabs: StageSurface) -> StagePane:
    return StagePane(
        type="pane", tabs=[StageTab(kind=t.kind, id=t.id) for t in tabs], active=0
    )


def _two(left: StagePane, right: StagePane) -> StageSplit:
    return StageSplit.model_validate(
        {
            "type": "split",
            "dir": "h",
            "children": [{"node": left, "size": 50}, {"node": right, "size": 50}],
        }
    )


def test_arrange_refuses_a_surface_in_two_panes() -> None:
    plan = StagePlan(_two(_pane(LIB), _pane(RUN)), 1)
    spec = SplitSpec(
        split="h", children=[PaneSpec(pane=1), PaneSpec(pane=2, show="lib")]
    )
    with pytest.raises(StageError, match="library"):
        plan.arrange(spec, {"lib": LIB})
    assert [p.tabs for p in plan.panes()] == [[LIB], [RUN]]


def test_arrange_keeps_one_copy_of_a_tab_named_twice_in_a_pane() -> None:
    plan = StagePlan(_pane(NET), 1)
    spec = PaneSpec(tabs=["a", "a", "b"], show="b")
    a, b = (
        StageSurface(kind="network", id="a.nc"),
        StageSurface(kind="network", id="b.nc"),
    )
    plan.arrange(spec, {"a": a, "b": b})
    (pane,) = plan.panes()
    assert pane.tabs == [a, b]
    assert pane.tabs[pane.active] == b


def test_add_moves_a_surface_out_of_its_old_pane() -> None:
    plan = StagePlan(_pane(LIB, NET), 1)
    plan.add(LIB, "right")
    panes = plan.panes()
    assert [p.tabs for p in panes] == [[NET], [LIB]]
    assert [p.tabs for p in panes if LIB in p.tabs] == [[LIB]]


def test_add_drops_the_pane_a_move_empties() -> None:
    plan = StagePlan(_two(_pane(LIB), _pane(RUN)), 1)
    plan.add(LIB, "right", of=2)
    assert [p.tabs for p in plan.panes()] == [[RUN], [LIB]]


def test_add_refuses_splitting_a_pane_from_itself() -> None:
    plan = StagePlan(_pane(LIB), 1)
    with pytest.raises(StageError, match="already"):
        plan.add(LIB, "right")
