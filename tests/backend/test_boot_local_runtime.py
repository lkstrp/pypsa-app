"""Local boot wires the shared pixi env store into the in-process call surface."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from contextgraph import Graph
from pypsa_app.backend import boot
from pypsa_app.backend.agent import skills_tools
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.runner import NodeBuildError, build_runners
from pypsa_app.backend.agent.tree import TreeError
from pypsa_app.backend.services.runs.compute.local import build_local_exec
from pypsa_app.backend.workdir.paths import pixi_store_dir
from tests.support.agent_llm import seed_agent_models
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


async def test_boot_refuses_a_subagent_model_outside_the_catalogue(
    engine_db: Session,
) -> None:
    seed_agent_models(engine_db, "good-model")
    settings_override(
        mode="server", agent={"subagent_models": {"diagnostician": "good-model"}}
    )
    await boot._verify_subagent_models()

    settings_override(
        mode="server", agent={"subagent_models": {"diagnostician": "other-model"}}
    )
    with pytest.raises(TreeError, match="other-model"):
        await boot._verify_subagent_models()


async def test_boot_refuses_an_unknown_subagent_name(engine_db: Session) -> None:
    seed_agent_models(engine_db, "good-model")
    settings_override(
        mode="server", agent={"subagent_models": {"nobody": "good-model"}}
    )

    with pytest.raises(TreeError, match="nobody"):
        await boot._verify_subagent_models()


async def test_boot_refuses_a_tier_mapped_outside_the_catalogue(
    engine_db: Session,
) -> None:
    seed_agent_models(engine_db, "good-model")
    settings_override(mode="server", agent={"model_tiers": {"fast": "good-model"}})
    await boot._verify_model_tiers()

    settings_override(mode="server", agent={"model_tiers": {"frontier": "other-model"}})
    with pytest.raises(TreeError, match=r"frontier.*other-model"):
        await boot._verify_model_tiers()


def test_boot_builds_the_packaged_graph() -> None:
    boot._build_node_runners()


def test_boot_refuses_a_node_naming_an_unknown_family(tmp_path: Path) -> None:
    graph = graph_folder(tmp_path, home=("skills", "nonesuch"))

    with pytest.raises(NodeBuildError, match=r"^node 'home': .*nonesuch"):
        boot._build_node_runners(lambda: build_runners(graph))


def test_boot_refuses_two_families_sharing_a_tool(tmp_path: Path) -> None:
    clash = SimpleNamespace(
        toolset=SimpleNamespace(id="feedback", tools=skills_tools.toolset.tools),
    )
    families = tuple(clash if f.toolset.id == "feedback" else f for f in FAMILIES)
    graph = graph_folder(tmp_path, side=("skills", "feedback"))

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*load_skill"):
        boot._build_node_runners(lambda: build_runners(graph, families=families))


def test_boot_refuses_an_autonomous_node_without_prose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = graph_folder(tmp_path, home=("skills",), side=("skills",))
    monkeypatch.setattr(
        Graph, "prose", lambda self, node_id: None if node_id == "side" else "x"
    )

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*prose"):
        boot._build_node_runners(lambda: build_runners(graph))
