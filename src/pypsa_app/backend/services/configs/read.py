"""A run's config as the endpoints serve it: the revision the run pinned."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import ConfigRevision
from pypsa_app.backend.schemas.run import ConfigDeviationsResponse
from pypsa_app.backend.services.configs.fold import leaf_diff, render_yaml
from pypsa_app.backend.services.configs.resolve import resolve_revision

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run


def _pinned(db: Session, run: Run) -> ConfigRevision:
    revision = (
        db.get(ConfigRevision, run.config_revision_id)
        if run.config_revision_id is not None
        else None
    )
    if revision is None:
        msg = "This run has no config revision"
        raise NotFoundError(msg)
    return revision


def run_config_text(db: Session, run: Run) -> str:
    """The folded YAML of the run's revision."""
    return render_yaml(resolve_revision(db, _pinned(db, run)).resolved)


def run_config_deviations(db: Session, run: Run) -> ConfigDeviationsResponse:
    """The leaves of the run's revision that differ from the base it resolves to."""
    revision = _pinned(db, run)
    resolution = resolve_revision(db, revision)
    return ConfigDeviationsResponse(
        base_sha=revision.workflow_sha,
        configfile=run.configfile or "",
        default_config_path=resolution.default_path or "",
        deviations=leaf_diff(resolution.resolved, resolution.base),
    )
