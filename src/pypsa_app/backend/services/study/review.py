"""The bundle review's storage and the submit gate's check of it."""

from __future__ import annotations

import contextlib
import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import ProjectRole, Study
from pypsa_app.backend.schemas.study import BundleReview
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.katalog.attached import attached_entry
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.run_spec import build_run_spec
from pypsa_app.backend.workdir.paths import (
    project_dir,
    study_review_config_file,
    study_review_configfile,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project
    from pypsa_app.backend.schemas.katalog import KatalogRun
    from pypsa_app.backend.services.access.policy import Access


def bundle_hash(bundle: Any, reference: KatalogRun | None = None) -> str:
    """Return the sha256 of the bundle and of the reference run it folds onto."""
    covered = bundle
    if reference is not None:
        folded = reference.model_dump(mode="json", include={"version", "config"})
        covered = [bundle, folded]
    canonical = json.dumps(covered, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def reviewed_hash(study: Study, project: Project) -> str:
    """Return the hash a review of the study's bundle covers now.

    The bundle's alone when its reference is not attached or cannot be fetched.
    """
    name = (study.bundle or {}).get("reference")
    entry = None
    if name is not None:
        with contextlib.suppress(UnavailableError):
            entry = attached_entry(project_dir(project), name)
    return bundle_hash(study.bundle, entry)


def review_refusal(study: Study, reference: KatalogRun | None) -> str | None:
    """Why the study's bundle may not submit onto `reference`, None when it may."""
    if study.review is None:
        return "no review of this bundle: call bundle_review"
    if study.review_bundle_hash != bundle_hash(study.bundle, reference):
        return (
            "the review is of an earlier bundle or reference: call bundle_review again"
        )
    blocking = [
        finding.target
        for finding in BundleReview.model_validate(study.review).findings
        if finding.severity == "blocking"
    ]
    if blocking:
        targets = ", ".join(blocking)
        return f"open blocking finding(s) on {targets}: resolve them and re-review"
    return None


def store_review(
    db: Session, study_id: UUID, review: dict[str, Any], reviewed_hash: str
) -> None:
    """Store a complete `BundleReview` dump and the `reviewed_hash` of what it read.

    Does not commit: the caller owns the transaction.
    """
    study = db.get(Study, study_id)
    if study is None:
        msg = f"study {study_id} not found"
        raise NotFoundError(msg)
    study.review = review
    study.review_bundle_hash = reviewed_hash


@dataclass(frozen=True)
class ReviewFold:
    """Return the bundle folded for a review dry run.

    That is the targets and the workdir-relative configfile, or the fail lines
    that stopped it.
    """

    targets: list[str] = field(default_factory=list)
    configfile: str = ""
    fails: list[str] = field(default_factory=list)


def fold_for_review(db: Session, access: Access, session: AgentSession) -> ReviewFold:
    """Gate the open study's bundle and write its folded config to the review path."""
    require(access, ProjectRole.EDITOR)
    study = open_study_of(db, session.id)
    if study is None:
        return ReviewFold(fails=["no open study"])
    project = access.project
    gated = gate(db, study, project)
    if gated.bundle is None or gated.verdict.failed:
        return ReviewFold(fails=gated.verdict.fail_lines().splitlines())
    spec = build_run_spec(
        project_dir(project), gated.profile, gated.bundle, gated.config_to_fold()
    )
    study_review_config_file(project, session.id).write_text(spec.config_text)
    # No run follows a review, so nothing else would publish the written file.
    request_publish(db, project.id, cause="write")
    db.commit()
    return ReviewFold(
        targets=spec.targets, configfile=study_review_configfile(session.id)
    )


__all__ = [
    "ReviewFold",
    "bundle_hash",
    "fold_for_review",
    "review_refusal",
    "reviewed_hash",
    "store_review",
]
