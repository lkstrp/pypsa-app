"""The process setup that every entry point runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.settings import current, settings
from recordstats import confine, pin
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path


def test_records_follow_directories_edited_later(tmp_path: Path) -> None:
    # What the api process passes, a model that an edit replaces.
    bootstrap(current())
    settings_override(app={"data_dir": str(tmp_path)})

    blob = (settings.store_path / "blob").resolve()
    root = settings.store_path.resolve()
    assert confine.allowed_target(blob, tmp_path / "record") == (blob, root)
    assert pin.private_dir().is_relative_to(settings.projects_path)
