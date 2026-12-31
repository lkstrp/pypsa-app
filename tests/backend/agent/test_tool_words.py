"""The chat's table of plain words covers exactly the assistant's tools."""

import re
from pathlib import Path

import pytest

from pypsa_app.backend.agent.primary import FAMILIES

TABLE = "frontend/app/src/features/assistant/tool-words.ts"
SOURCE = Path(__file__).resolve().parents[3] / TABLE


def _table_names() -> set[str]:
    body = re.search(
        r"^const TOOL_WORDS: Record<string, ToolWords> = \{\n(.*?)^\}$",
        SOURCE.read_text(encoding="utf-8") if SOURCE.is_file() else "",
        re.MULTILINE | re.DOTALL,
    )
    names = set(re.findall(r'^  "?(\w+)"?:', body[1], re.MULTILINE)) if body else set()
    if not names:
        pytest.fail(f"TOOL_WORDS not found in {TABLE}: it moved or changed shape")
    return names


def test_every_tool_has_words_and_every_entry_a_tool() -> None:
    tools = {name for family in FAMILIES for name in family.toolset.tools}
    table = _table_names()
    problems = []
    if missing := sorted(tools - table):
        problems.append(f"tools without words, add an entry: {', '.join(missing)}")
    if left_over := sorted(table - tools):
        problems.append(
            f"entries without a tool, remove the entry: {', '.join(left_over)}"
        )
    assert not problems, f"{TABLE}: {'; '.join(problems)}"
