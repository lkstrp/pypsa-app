"""A two-node context graph folder, `home` spawning `side`, for runner tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from contextgraph import Graph, load_graph

if TYPE_CHECKING:
    from pathlib import Path

HOME = (
    "from _reports import Done\n"
    "from contextgraph import Interactive, Next, Spawn\n"
    "node = Interactive(id='home', entry=True, next=(Next('home'),),\n"
    "    description='Stay home.',\n"
    "    tools={tools!r},\n"
    "    spawn=(Spawn('side', blocking=False, report=Done),))\n"
)
SIDE = (
    "from _reports import Done\n"
    "from contextgraph import Autonomous\n"
    "node = Autonomous(id='side', report=Done, tools={tools!r},\n"
    "    description='Does a side job.')\n"
)


def graph_folder(
    folder: Path, *, home: tuple[str, ...] = (), side: tuple[str, ...] = ()
) -> Graph:
    """Write the graph into `folder`, `home` and `side` holding the given families."""
    files = {
        "_reports.py": "from contextgraph import Fields\n"
        "class Done(Fields):\n    ok: bool\n",
        "home.py": HOME.format(tools=home),
        "side.py": SIDE.format(tools=side),
        "home.md": "Home prose.\n",
        "side.md": "Side prose.\n",
    }
    for name, text in files.items():
        (folder / name).write_text(text)
    return load_graph(folder)
