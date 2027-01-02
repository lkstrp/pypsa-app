"""The network listing and the project-scoped access guard over the tools."""

import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.agent import networks_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.documents import DocumentListItem
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent import run_context
from tests.support.agent_services import stub_service
from tests.support.jobs import drain_jobs
from tests.support.networks import add_available_network

BASE_RUN = uuid.UUID("0000000a-0000-0000-0000-000000000001")


async def test_list_networks_returns_paths_and_states(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = engine_db.get(Project, deps.project_id)
    source = project_dir(project) / "results/base.nc"
    source.parent.mkdir(parents=True)
    source.touch()
    listing = stub_service(
        monkeypatch,
        networks_tools,
        "list_project_networks",
        returns=ProjectNetworkListResponse(
            data=[
                NetworkEntry(
                    path="results/base.record",
                    state="ready",
                    name="base",
                    run_id=BASE_RUN,
                    source_path="results/base.nc",
                    version="1",
                    origin="converted",
                ),
                NetworkEntry(
                    path='weird "x"%.record',
                    state="ready",
                    name="weird",
                    origin="upload",
                ),
                NetworkEntry(
                    path="results/new.nc",
                    state="failed",
                    name="new",
                    error="not a network",
                    origin="converted",
                ),
                NetworkEntry(
                    path="results/slow.nc",
                    state="converting",
                    name="slow",
                    origin="converted",
                ),
                NetworkEntry(
                    path="results/old.record",
                    state="available",
                    name="old",
                    origin="converted",
                ),
            ]
        ),
    )

    result = await networks_tools.list_networks(run_context(deps))

    assert listing.called
    assert (result["total"], result["note"]) == (5, "")
    assert result["rows"] == [
        {
            "path": "results/base.record",
            "state": "ready",
            "name": "base",
            "source_path": "results/base.nc",
            "run_id": str(BASE_RUN),
            "ref": ':network{id="results/base.record"}',
        },
        {
            "path": 'weird "x"%.record',
            "state": "ready",
            "name": "weird",
            "ref": ":network{id='weird \"x\"%.record'}",
        },
        {
            "path": "results/new.nc",
            "state": "failed",
            "name": "new",
            "error": "not a network",
        },
        {"path": "results/slow.nc", "state": "converting", "name": "slow"},
        {"path": "results/old.record", "state": "available", "name": "old"},
    ]


def _stub_listing(monkeypatch: pytest.MonkeyPatch, *entries: NetworkEntry) -> None:
    stub_service(
        monkeypatch,
        networks_tools,
        "list_project_networks",
        returns=ProjectNetworkListResponse(data=list(entries)),
    )


def _entry(path: str, **fields: str) -> NetworkEntry:
    fields = {"state": "ready", "name": "net", "origin": "upload"} | fields
    return NetworkEntry.model_validate({"path": path} | fields)


async def test_list_networks_caps_the_rows_and_names_the_prefix(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_listing(monkeypatch, *(_entry(f"results/{i:03}.record") for i in range(201)))

    result = await networks_tools.list_networks(run_context(deps))

    assert result["total"] == 201
    assert [r["path"] for r in result["rows"]] == [
        f"results/{i:03}.record" for i in range(200)
    ]
    assert result["note"].startswith("Showing the first 200 of 201 networks.")
    assert "`prefix`" in result["note"]


@pytest.mark.parametrize(
    ("prefix", "paths"),
    [("results/", ["results/a.record", "results/b.record"]), ("nowhere/", [])],
    ids=["a-folder", "no-match"],
)
async def test_list_networks_keeps_the_paths_under_the_prefix(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
    paths: list[str],
) -> None:
    _stub_listing(
        monkeypatch,
        _entry("results/a.record"),
        _entry("uploads/results/c.record"),
        _entry("results/b.record"),
    )

    result = await networks_tools.list_networks(run_context(deps), prefix)

    assert [r["path"] for r in result["rows"]] == paths
    assert (result["total"], result["note"]) == (len(paths), "")


async def test_list_networks_cuts_long_text_but_never_the_path(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = f"results/{'p' * 300}.nc"
    _stub_listing(
        monkeypatch,
        _entry(path, state="failed", name="n" * 300, error="e" * 300),
    )

    result = await networks_tools.list_networks(run_context(deps))

    assert result["rows"] == [
        {
            "path": path,
            "state": "failed",
            "name": "n" * 199 + "…",
            "error": "e" * 199 + "…",
        }
    ]


async def test_list_networks_of_a_deleted_project_is_an_error(
    engine_db, deps: TurnDeps
) -> None:
    engine_db.delete(engine_db.get(Project, deps.project_id))
    engine_db.commit()

    result = await networks_tools.list_networks(run_context(deps))

    assert result == {"error": "Project not found"}


def test_networks_family_text_teaches_no_renaming() -> None:
    networks = TREE.family("networks")
    assert "-<Type>" not in networks
    assert "rename note" not in networks


async def test_describe_network_converts_an_available_one_and_then_profiles_it(
    engine_db, deps: TurnDeps
) -> None:
    from pypsa_app.backend.models import Project

    project = engine_db.get(Project, deps.project_id)
    path = add_available_network(engine_db, project, "results/old.nc")

    first = await networks_tools.describe_network(run_context(deps), path)
    drain_jobs(kinds=("reconcile",))
    second = await networks_tools.describe_network(run_context(deps), path)

    assert first == {
        "path": path,
        "state": "converting",
        "note": "The network is being prepared, which takes a moment. "
        "Call describe_network again.",
    }
    assert second["profile"]["bus_count"] > 0


def _board(*, hidden: bool = False):
    from pypsa_app.backend.schemas.boards import Board

    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["results/base.record"],
    }
    figures = [
        {
            "entry_id": "u-1",
            "slug": None,
            "definition": definition,
            "title": "Asked",
            "gist": None,
            "origin": "asked",
            "document": None,
        }
    ]
    if not hidden:
        figures.insert(
            0,
            {
                "entry_id": "b",
                "slug": "b",
                "definition": definition,
                "title": "B",
                "gist": None,
                "origin": "catalogue",
                "document": None,
            },
        )
    return Board.model_validate(
        {
            "scope_kind": "results",
            "scope_id": "results/base.record",
            "name": "base",
            "version": "v",
            "figures": figures,
            "hidden": [] if not hidden else [{"slug": "b", "title": "B"}],
            "skipped": [],
            "missing": [],
        }
    )


def _profile() -> dict[str, object]:
    return {
        "solved": False,
        "stochastic": False,
        "multi_period": False,
        "periods": [],
        "horizon": None,
        "snapshot_count": 0,
        "snapshot_start": None,
        "snapshot_end": None,
        "snapshot_step": None,
        "weighted_hours": 0.0,
        "bus_count": 0,
        "countries": [],
        "components": {},
        "carriers": [],
        "storage_carriers": [],
        "generator_carriers": [],
        "bus_carriers": [],
        "atmosphere": None,
        "emission_factors": {},
        "co2_limit": None,
    }


def test_the_family_prose_names_describe_network_and_create_chart() -> None:
    networks = TREE.family("networks")

    assert "`describe_network`" in networks
    assert "`create_chart`" in networks


async def _described(deps, monkeypatch, board):
    from pypsa_app.backend.schemas.catalogue import NetworkCatalogue

    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["results/base.record"],
    }
    catalogue = NetworkCatalogue.model_validate(
        {
            "profile": _profile(),
            "entries": [
                {"slug": "a", "title": "A", "role": "r", "skipped": "UNSOLVED"},
                {"slug": "b", "title": "B", "role": "r", "definition": definition},
            ],
        }
    )
    opened = stub_service(
        monkeypatch, networks_tools, "open_network", returns=Path("no-record")
    )
    stub_service(monkeypatch, networks_tools, "network_catalogue", returns=catalogue)
    stub_service(monkeypatch, networks_tools.boards, "board", returns=board)
    result = await networks_tools.describe_network(
        run_context(deps), "results/base.record"
    )
    assert opened.args[2] == "results/base.record"
    return result


async def test_describe_network_gives_entry_ids_and_appended_figures(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _described(deps, monkeypatch, _board())

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["entry_id"] == "b"
    assert by_slug["b"]["address"] == "network:results/base.record#results/b"
    assert "entry_id" not in by_slug["a"]
    assert by_slug["a"]["skipped"] == "UNSOLVED"
    assert by_slug["b"].get("skipped") is None
    returned = by_slug["b"]["definition"]
    assert returned["source"] == "statistics"
    assert returned["query"]["metric"] == "optimal_capacity"
    assert returned["networks"] == ["results/base.record"]
    assert result["profile"]["electricity"] is None
    assert "source_path" not in result
    assert "address" not in by_slug["a"]
    assert result["board"] == [
        {
            "entry_id": "u-1",
            "title": "Asked",
            "origin": "asked",
            "address": "network:results/base.record#results/u-1",
        }
    ]


async def test_describe_network_gives_a_figure_with_a_chart_its_chart_address(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board()
    address = "chart:7b0f3f2e-52a4-4a0b-9a2f-2f9d1c0e4a11"
    chart = DocumentListItem.model_construct(address=address)
    board.figures[0] = board.figures[0].model_copy(update={"document": chart})

    result = await _described(deps, monkeypatch, board)

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["address"] == address


async def test_describe_network_shows_an_adjusted_slot_its_adjusted_definition(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board()
    adjusted = board.figures[0].model_copy(
        update={
            "origin": "adjusted",
            "definition": board.figures[0].definition.model_copy(
                update={"query": {"metric": "energy_balance"}}
            ),
        }
    )
    board.figures[0] = adjusted

    result = await _described(deps, monkeypatch, board)

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["definition"]["query"] == {"metric": "energy_balance"}
    assert by_slug["b"]["entry_id"] == "b"


async def test_describe_network_marks_hidden_entries(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _described(deps, monkeypatch, _board(hidden=True))

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["entry_id"] == "b"
    assert by_slug["b"]["hidden"] is True
    assert "address" not in by_slug["b"]
