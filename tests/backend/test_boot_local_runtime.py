"""Local boot wires the shared pixi env store into the in-process call surface."""

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from contextgraph import Graph
from pypsa_app.backend import boot
from pypsa_app.backend.agent import stage_tools
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.runner import NodeBuildError, build_runners
from pypsa_app.backend.agent.tree import CONTEXT_ROOT
from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.runs.compute.local import build_local_exec
from pypsa_app.backend.workdir.paths import pixi_store_dir
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.graph_folder import graph_folder
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override


async def test_local_exec_installs_envs_into_the_pixi_store(
    tmp_path: Path,
) -> None:
    (tmp_path / "bin").mkdir()
    pixi = write_fake_pixi(tmp_path / "bin")
    configured = settings_override(
        mode="local",
        runs={"pixi_path": str(pixi)},
        app={"data_dir": str(tmp_path / "data")},
    )
    workdir = tmp_path / "wf"
    workdir.mkdir()
    (workdir / "pixi.lock").write_text("version: 6\n")
    (workdir / "pixi.toml").write_text("[project]\nname = 'x'\n")

    local_exec = build_local_exec(configured)
    ref = await local_exec.surface().envs.ensure_env(str(workdir))

    manifest = Path(ref.manifest_path)
    assert manifest.is_relative_to(pixi_store_dir())
    assert await asyncio.to_thread(manifest.is_file)


@pytest.mark.parametrize("seeded", [(), ("good-model",)], ids=["empty", "seeded"])
async def test_boot_warns_about_a_tier_mapped_outside_the_catalogue(
    engine_db: Session, caplog: pytest.LogCaptureFixture, seeded: tuple[str, ...]
) -> None:
    seed_agent_models(engine_db, *seeded)
    settings_override(mode="server", agent={"model_tiers": {"frontier": "other-model"}})

    with caplog.at_level(logging.WARNING):
        await boot._check_model_tiers()

    assert "maps tier frontier to model other-model" in caplog.text


async def test_boot_goes_on_when_the_model_sync_raises(
    engine_db: Session,
    fakellm_endpoint: FakeEndpoint,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def explode(*_: object) -> None:
        msg = "insert blew up"
        raise RuntimeError(msg)

    runtime_settings.write(
        engine_db, {"agent.llm_base_url": fakellm_endpoint.url}, actor="test"
    )

    event.listen(AgentModel, "before_insert", explode)
    try:
        with caplog.at_level(logging.WARNING, logger=boot.__name__):
            await boot._sync_agent_models()
    finally:
        event.remove(AgentModel, "before_insert", explode)

    [record] = [r for r in caplog.records if r.name == boot.__name__]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None
    assert str(record.exc_info[1]) == "insert blew up"
    assert engine_db.query(AgentModel).all() == []


def test_boot_builds_the_packaged_graph() -> None:
    boot._build_node_runners()


def test_boot_needs_no_skills_directory() -> None:
    assert not (CONTEXT_ROOT / "skills").exists()
    build_runners(chat_graph())


def test_boot_refuses_a_node_naming_an_unknown_family(tmp_path: Path) -> None:
    graph = graph_folder(tmp_path, home=("stage", "nonesuch"))

    with pytest.raises(NodeBuildError, match=r"^node 'home': .*nonesuch"):
        boot._build_node_runners(lambda: build_runners(graph))


def test_boot_refuses_two_families_sharing_a_tool(tmp_path: Path) -> None:
    clash = SimpleNamespace(
        toolset=SimpleNamespace(id="feedback", tools=stage_tools.toolset.tools),
    )
    families = tuple(clash if f.toolset.id == "feedback" else f for f in FAMILIES)
    graph = graph_folder(tmp_path, side=("stage", "feedback"))

    with pytest.raises(
        NodeBuildError, match=r"^node 'side': .*(show_on_stage|arrange_stage)"
    ):
        boot._build_node_runners(lambda: build_runners(graph, families=families))


def test_boot_refuses_an_autonomous_node_without_prose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = graph_folder(tmp_path, home=("stage",), side=("stage",))
    monkeypatch.setattr(
        Graph, "prose", lambda self, node_id: None if node_id == "side" else "x"
    )

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*prose"):
        boot._build_node_runners(lambda: build_runners(graph))
