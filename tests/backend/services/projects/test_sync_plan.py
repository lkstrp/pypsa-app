"""`plan_sync` decides a workdir sync from its facts alone."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.projects.publish import SyncPlan, plan_sync

V = 5
# The workdir present, nothing holding it.
BASE = {
    "marker": V - 1,
    "version": V,
    "eager": False,
    "busy": False,
    "pending": False,
    "workdir_exists": True,
}
SKIP = SyncPlan("skip", held=False)
HELD = SyncPlan("skip", held=True)
MATERIALISE = SyncPlan("materialise", held=False)
FILL = SyncPlan("fill_tier", held=False)


@pytest.mark.parametrize(
    ("facts", "plan"),
    [
        pytest.param({"marker": V + 1}, SKIP, id="newer-marker"),
        pytest.param({"marker": V + 1, "eager": True}, SKIP, id="newer-marker-eager"),
        pytest.param(
            {"marker": V + 1, "busy": True, "eager": True}, SKIP, id="newer-held-eager"
        ),
        pytest.param({"marker": V}, SKIP, id="current"),
        pytest.param({"marker": V, "busy": True}, SKIP, id="current-busy"),
        pytest.param({"marker": V, "eager": True}, FILL, id="current-eager"),
        pytest.param(
            {"marker": V, "eager": True, "busy": True}, FILL, id="current-eager-busy"
        ),
        pytest.param(
            {"marker": V, "eager": True, "pending": True},
            FILL,
            id="current-eager-pending",
        ),
        pytest.param({"busy": True}, HELD, id="busy-below"),
        pytest.param({"marker": None, "busy": True}, HELD, id="busy-cold"),
        pytest.param({"pending": True}, HELD, id="pending-below"),
        pytest.param(
            {"busy": True, "eager": True},
            SyncPlan("fill_tier", held=True),
            id="busy-below-eager",
        ),
        pytest.param(
            {"pending": True, "workdir_exists": False, "marker": None},
            MATERIALISE,
            id="pending-no-workdir",
        ),
        pytest.param(
            {"busy": True, "workdir_exists": False, "marker": None},
            HELD,
            id="busy-no-workdir",
        ),
        pytest.param({}, MATERIALISE, id="below"),
        pytest.param({"marker": None}, MATERIALISE, id="cold"),
        pytest.param({"eager": True}, MATERIALISE, id="below-eager"),
    ],
)
def test_plan_sync(facts: dict[str, object], plan: SyncPlan) -> None:
    assert plan_sync(**{**BASE, **facts}) == plan
