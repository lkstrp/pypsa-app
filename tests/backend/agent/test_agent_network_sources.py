"""The code the instructions give for networks, run on what the tools return."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.agent import katalog_tools, networks_tools
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.networks.reconcile import reconcile
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    StatisticsQuery,
    compute_statistics,
    set_record_link_roots,
)
from tests.support.agent import deps_for, run_context
from tests.support.katalog import (  # noqa: F401
    FakeKatalog,
    db,
    katalog,
    mode,
    settings_overrides,
    write_run,
)
from tests.support.networks import (
    add_available_network,
    add_record_network,
    check_by_study,
    clashing_network_file,
    convert_in_place,
    example_network,
    solved,
    stage_file,
    stamp_record,
    tiny,
    write_nc,
)
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pydantic_ai import RunContext
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User

MODEL = "pypsa-eur"


@pytest.fixture
def owner(db: Session) -> User:  # noqa: F811
    return add_user(db)


@pytest.fixture
def project(db: Session, owner: User) -> Project:  # noqa: F811
    project = add_project(db, owner)
    project.model_id = MODEL
    db.commit()
    project_dir(project).mkdir(parents=True, exist_ok=True)
    return project


@pytest.fixture
def ctx(
    db: Session,  # noqa: F811
    owner: User,
    project: Project,
) -> RunContext[TurnDeps]:
    info = ProjectDirInfo(
        project_id=str(project.id), workdir=str(project_dir(project)), model_id=MODEL
    )
    return run_context(deps_for(db, user=owner, project_row=project, project=info))


async def _rows(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    return (await networks_tools.list_networks(ctx))["rows"]


def _code_block(family: str) -> str:
    """The one Python block in the instructions of `family`."""
    [block] = re.findall(r"```python\n(.*?)```", TREE.family(family), re.DOTALL)
    return block


def _opened(source_path: str) -> pypsa.Network:
    """Run the instructions' expression for a source, from the current directory."""
    [code] = re.findall(
        r"`(pypsa\.Network\(\"<source_path>\"\))`", TREE.family("networks")
    )
    return eval(code.replace("<source_path>", source_path), {"pypsa": pypsa})


async def _convert(project: Project, tmp_path: Path, **_: object) -> None:
    del tmp_path
    write_nc(project_dir(project) / "results/base.nc")
    convert_in_place(project, "results/base.nc")


async def _upload(project: Project, tmp_path: Path, **_: object) -> None:
    stage_file(project, write_nc(tmp_path / "mine.nc"))
    reconcile(project)


async def _attach(
    project: Project,
    tmp_path: Path,
    *,
    ctx: RunContext[TurnDeps],
    katalog: FakeKatalog,  # noqa: F811
) -> None:
    del project
    katalog.publish(write_run(tmp_path / "v1", "alpha"))
    settings_override(katalog={"url": katalog.url})
    [run] = (await katalog_tools.find_runs(ctx))["runs"]
    await katalog_tools.attach_run(ctx, "alpha", [run["files"][0]["path"]])


@pytest.mark.parametrize("arrive", [_convert, _upload, _attach])
async def test_a_listed_source_opens_as_the_instructions_say(
    ctx: RunContext[TurnDeps],
    project: Project,
    katalog: FakeKatalog,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arrive,
) -> None:
    # An attached record is links into the store, which a read otherwise refuses.
    set_record_link_roots(store_dir)
    await arrive(project, tmp_path, ctx=ctx, katalog=katalog)

    [row] = await _rows(ctx)

    assert row["state"] == "ready"
    monkeypatch.chdir(project_dir(project))
    assert len(_opened(row["source_path"]).buses) > 0
    described = await networks_tools.describe_network(ctx, row["path"])
    assert described["source_path"] == row["source_path"]


async def test_an_available_source_opens_before_its_conversion(
    ctx: RunContext[TurnDeps],
    db: Session,  # noqa: F811
    project: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_available_network(db, project, "results/step.nc")

    [row] = await _rows(ctx)

    assert row["state"] == "available"
    monkeypatch.chdir(project_dir(project))
    assert len(_opened(row["source_path"]).buses) > 0


async def test_a_record_without_a_source_opens_as_the_instructions_say(
    ctx: RunContext[TurnDeps], project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_record_network(project, "results/own.record", tiny())

    [row] = await _rows(ctx)

    assert row["state"] == "ready"
    assert "source_path" not in row
    assert "source_path" not in await networks_tools.describe_network(ctx, row["path"])
    monkeypatch.chdir(project_dir(project))
    scope: dict[str, Any] = {}
    exec(_code_block("networks").replace("<path>", row["path"]), scope)
    assert len(scope["n"].buses) > 0


@pytest.mark.parametrize(
    ("source", "exists"),
    [("results/old.nc", False), ("results/old.xlsx", True), ("results/old.NC", True)],
    ids=["gone", "excel", "upper-case-suffix"],
)
async def test_a_source_pypsa_cannot_open_is_left_out(
    ctx: RunContext[TurnDeps], project: Project, source: str, *, exists: bool
) -> None:
    stamp_record(project, "results/old.record", name="old", source_path=source)
    if exists:
        (project_dir(project) / source).write_bytes(b"a network")

    [row] = await _rows(ctx)

    assert row["path"] == "results/old.record"
    assert "source_path" not in row
    assert "source_path" not in await networks_tools.describe_network(ctx, row["path"])


async def test_a_refused_network_carries_its_source_and_its_error(
    ctx: RunContext[TurnDeps],
    db: Session,  # noqa: F811
    project: Project,
) -> None:
    check_by_study(db, project, "results/clash.nc")
    clashing_network_file(project_dir(project) / "results/clash.nc")
    reconcile(project)

    [row] = await _rows(ctx)

    assert row["state"] == "failed"
    assert row["source_path"] == "results/clash.nc"
    assert row["error"]


def _solved_two_periods() -> pypsa.Network:
    """Two periods with a wind generator on a series and a gas one without."""
    n = pypsa.Network()
    hours = pd.date_range("2020-01-01", periods=2, freq="h")
    n.set_snapshots(pd.MultiIndex.from_product([[2020, 2030], hours]))
    n.investment_periods = [2020, 2030]
    n.add("Carrier", ["AC", "wind", "gas"])
    n.add("Bus", "b", carrier="AC")
    built = {"bus": "b", "p_nom": 10.0, "build_year": 2020, "lifetime": 20}
    availability = pd.Series([0.5, 0.9, 0.4, 1.0], index=n.snapshots)
    n.add("Generator", "w", carrier="wind", p_max_pu=availability, **built)
    n.add("Generator", "g", carrier="gas", marginal_cost=5.0, **built)
    n.add("Load", "l", bus="b", p_set=6.0)
    _status, condition = n.optimize(solver_name="highs", multi_investment_periods=True)
    assert condition == "optimal", condition
    return n


def _by_carrier(curtailment: pd.Series | pd.DataFrame) -> dict[str, float]:
    """PyPSA's curtailment per carrier, over all components and periods."""
    if isinstance(curtailment, pd.DataFrame):
        curtailment = curtailment.sum(axis=1)
    return curtailment.groupby("carrier").sum().to_dict()


@pytest.mark.parametrize(
    "network",
    [lambda: solved(example_network("ac_dc_meshed")), _solved_two_periods],
    ids=["ac_dc_meshed", "two-periods"],
)
def test_the_curtailment_script_gives_the_number_of_the_app(
    network: Callable[[], pypsa.Network], tmp_path: Path
) -> None:
    n = network()
    record = tmp_path / "n.record"
    write_network_record(n, record)
    query = StatisticsQuery(metric="curtailment", networks=["n"], groupby=["carrier"])
    frame = compute_statistics(query, [record]).frame
    app = frame.groupby("carrier")["value"].sum().to_dict()

    scope: dict[str, Any] = {"n": n}
    exec(_code_block("exec"), scope)

    assert app["wind"] > 0
    assert _by_carrier(scope["c"]) == pytest.approx(app, abs=1e-4)
    # Once PyPSA gives the same number, the instructions can drop the exception.
    plain = _by_carrier(n.statistics.curtailment())
    assert plain != pytest.approx(app, abs=1e-4)
