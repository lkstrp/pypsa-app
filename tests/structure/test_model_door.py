"""Only `backend/agent/model.py` builds a model, so every model call is metered."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

import pytest

from tests.structure.walker import (
    SRC_ROOT,
    calls_named,
    imports_of,
    names_and_attrs_of,
    parse,
    py_files,
)

if TYPE_CHECKING:
    from pathlib import Path

DOOR = SRC_ROOT / "pypsa_app" / "backend" / "agent" / "model.py"


def _builds_a_model(name: str) -> bool:
    """Whether a dotted import is a provider, a model module or `infer_model`.

    The classes `pydantic_ai.models` itself exports and its wrapper base are free.
    """
    match name.split("."):
        case ["pydantic_ai", "providers", *_]:
            return True
        case ["pydantic_ai", "models", member, *_]:
            return member[0].islower() and member != "wrapper"
    return False


def _models_named(tree: ast.AST) -> set[str]:
    """String literals passed as a model, from which an agent builds one itself."""
    given = [call.args[0] for call in calls_named(tree, "Agent") if call.args]
    given += [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.keyword) and node.arg == "model"
    ]
    return {
        node.value
        for node in given
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def _offences(path: Path) -> set[str]:
    found = {name for name in imports_of(path) if _builds_a_model(name)}
    found |= _models_named(parse(path))
    return found | (names_and_attrs_of(path) & {"infer_model"})


def test_only_the_model_module_builds_a_model() -> None:
    offenders = {
        str(path.relative_to(SRC_ROOT)): sorted(found)
        for path in py_files(SRC_ROOT / "pypsa_app")
        if path != DOOR and (found := _offences(path))
    }
    assert not offenders, f"build models with `agent.model.build_model`: {offenders}"


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("from pydantic_ai.models.openai import OpenAIChatModel", True),
        ("from pydantic_ai.models import openai", True),
        ("import pydantic_ai.models.google", True),
        ("from pydantic_ai.providers.openai import OpenAIProvider", True),
        ("from pydantic_ai import providers", True),
        ("from pydantic_ai.models import infer_model", True),
        ("from pydantic_ai import models\nmodels.infer_model('x')", True),
        ("from pydantic_ai import Agent\nAgent('openai:gpt-4o')", True),
        ("import pydantic_ai\npydantic_ai.Agent(model='openai:gpt-4o')", True),
        ("title_agent.run(prompt, model='openai:gpt-4o')", True),
        ("from pydantic_ai import Agent\nAgent(built, name='title')", False),
        ("title_agent.run('openai:gpt-4o', model=built)", False),
        ("from pydantic_ai.models import Model, StreamedResponse", False),
        ("from pydantic_ai.models.wrapper import WrapperModel", False),
    ],
)
def test_the_scan_tells_an_offender(
    tmp_path: Path, source: str, *, caught: bool
) -> None:
    path = tmp_path / "module.py"
    path.write_text(source)

    assert bool(_offences(path)) is caught
