"""Records written once per process and copied into each test.

Writing a record takes seconds however small the network is, copying one takes
milliseconds. A template is keyed by the function that builds its network.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
import uuid
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import write_network_record
from tests.support.networks import RecordedNetwork, dispatch_network, solved
from tests.support.users import add_project

if TYPE_CHECKING:
    from collections.abc import Callable

    import pypsa

    from pypsa_app.backend.models import Project


@cache
def template(build: Callable[[], pypsa.Network]) -> tuple[pypsa.Network, Path]:
    """The network `build` makes and its record. Read them, never edit them."""
    network = build()
    root = Path(tempfile.mkdtemp(prefix="record-template-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    record = root / "template.record"
    write_network_record(network, record)
    return network, record


def solved_dispatch_network() -> pypsa.Network:
    """The builder of the solved `dispatch_network`, shared so its record is too."""
    return solved(dispatch_network())


def copy_record(build: Callable[[], pypsa.Network], dest: Path) -> Path:
    """A copy of `build`'s record at `dest`, the test's own."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copytree(template(build)[1], dest))


def add_record_copy(
    project: Project, rel: str, build: Callable[[], pypsa.Network]
) -> str:
    """`add_record_network` with a copy of `build`'s record, returns `rel`."""
    copy_record(build, project_dir(project) / rel)
    return rel


def recorded_copy(
    build: Callable[[], pypsa.Network], rel: str | None = None
) -> RecordedNetwork:
    """`write_record_network` with a copy of `build`'s record, in a new project."""
    with new_session() as db:
        system = db.scalars(select(User).where(User.username == "system")).one()
        project = add_project(db, system)
    rel = rel or f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_copy(project, rel, build)
    return RecordedNetwork(project.id, rel, project_dir(project) / rel)
