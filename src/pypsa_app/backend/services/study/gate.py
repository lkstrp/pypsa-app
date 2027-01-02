"""The one gate behind `write_bundle`, `check_study` and `submit_bundle`.

Parses the study's draft once, resolves the profile once, loads what the pure
checks take (schema, default config, consumer index, card resolver) and merges
the bundle, config-static, citation and pre-bundle specs verdicts.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from boundedyaml import YamlBudgetError, read_bounded
from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.schemas.study import Bundle, Verdict
from pypsa_app.backend.services.projects.project import current_workflow
from pypsa_app.backend.services.projects.source import fill_project
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.services.study.bundle import check_bundle
from pypsa_app.backend.services.study.checks.config_static import (
    has_bounded_alternatives,
)
from pypsa_app.backend.services.study.checks.reference import (
    Reference,
    resolve_reference,
)
from pypsa_app.backend.services.study.checks.workflow_code import (
    WorkflowCode,
    refuse_oversized,
)
from pypsa_app.backend.services.study.checks.workflow_edits import WorkflowEdits
from pypsa_app.backend.services.study.lifecycle import prior_run_ids
from pypsa_app.backend.services.study.run_spec import (
    checked_config,
    dump_config,
    fold_config,
    run_folder,
)
from pypsa_app.backend.services.study.specs import check_specs
from pypsa_app.backend.workdir.paths import has_source, no_source_detail, project_dir
from pypsa_app.backend.workflows.config import first_present, load_config_file
from pypsa_app.backend.workflows.profile import knowledge_for, profile_for_project

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from knowledge import ConfigLayout
    from pypsa_app.backend.models import Project, Study
    from pypsa_app.backend.workflows.profile import WorkflowProfile

_MAX_SCHEMA_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class Gated:
    """The parsed draft, the profile it was checked under and the merged verdict."""

    bundle: Bundle | None
    profile: WorkflowProfile | None
    verdict: Verdict
    reference: Reference | None = None

    def config_to_fold(self) -> dict[str, Any] | None:
        """Return the reference run's config, None without a reference.

        Raises `UnavailableError` when the reference could not be read, as a run
        built without its config would solve another model.
        """
        if self.reference is None:
            return None
        if self.reference.run is None:
            name = self.bundle.reference if self.bundle else None
            msg = (
                f"could not read the reference '{name}' -- try again once the "
                "Katalog is reachable or the run is attached"
            )
            raise UnavailableError(msg)
        return self.reference.run.config


def load_default_config(
    model_root: Path, layout: ConfigLayout, *, profiled: bool, verdict: Verdict
) -> dict[str, Any] | None:
    """Return the workflow's key-existence source: the first present default config.

    Without a profile, the first present installed config stands in when no
    default exists.
    """
    candidates = layout.defaults if profiled else (*layout.defaults, *layout.installed)
    rel = first_present(model_root, candidates)
    if rel is not None:
        try:
            doc = load_config_file(model_root / rel)
        except YamlBudgetError as e:
            verdict.fail(
                "config-default-unparseable", f"{rel} is too large to load: {e}"
            )
            return None
        except (OSError, yaml.YAMLError) as e:
            # The text of `e` can hold a line of a linked file.
            verdict.fail(
                "config-default-unparseable",
                f"{rel} could not be read as YAML ({type(e).__name__})",
            )
            return None
        if not isinstance(doc, dict):
            verdict.warn(
                "config-default-shape",
                f"{rel}: top level is not a mapping -- key checks skipped",
            )
            return None
        return doc
    if profiled:
        verdict.warn(
            "config-default-missing",
            "no default config in the workflow checkout -- is it checked out?",
        )
    else:
        verdict.warn(
            "config-default-missing",
            "no default config in this workflow -- config keys not checked",
        )
    return None


def _read_schema(path: Path, rel: str, verdict: Verdict) -> dict[str, Any] | None:
    """Return the schema file's JSON object, else fail `schema-unparseable`."""
    try:
        with path.open("rb") as handle:
            doc = json.loads(read_bounded(handle, _MAX_SCHEMA_BYTES))
    except YamlBudgetError:
        verdict.fail("schema-unparseable", f"{rel} is too large to load")
        return None
    except (OSError, ValueError, RecursionError) as e:
        # The text of `e` can hold a host path.
        verdict.fail(
            "schema-unparseable",
            f"{rel} could not be read as JSON ({type(e).__name__})",
        )
        return None
    if not isinstance(doc, dict):
        verdict.fail("schema-unparseable", f"{rel}: top level is not an object")
        return None
    return doc


def load_default_schema(
    model_root: Path, layout: ConfigLayout, verdict: Verdict
) -> dict[str, Any] | None:
    """Return the workflow's config JSON schema, None when none is declared.

    It is also None when absent, unreadable or too complex to walk.

    An absent declared one records `schema-skip`, an unreadable one fails
    `schema-unparseable` and one with unbounded alternatives `schema-too-complex`.
    """
    rel = layout.schema_file
    if rel is None:
        return None
    candidate = model_root / rel
    if not candidate.is_file():
        verdict.skip(
            "schema-skip",
            f"no {rel} in the model checkout -- keys "
            "checked against the default config instead",
        )
        return None
    doc = _read_schema(candidate, rel, verdict)
    if doc is None:
        return None
    if not has_bounded_alternatives(doc):
        verdict.fail(
            "schema-too-complex",
            f"{rel}: its anyOf/oneOf alternatives expand too far or refer back "
            "to themselves, or its $refs are too long or too many",
        )
        return None
    return doc


def _parse(draft: Any) -> tuple[Bundle | None, Verdict]:
    """Return the draft as a `Bundle`, else the verdict saying why not."""
    verdict = Verdict(checker="bundle")
    if draft is None:
        verdict.fail("bundle-missing", "no bundle written yet: call write_bundle")
        return None, verdict
    try:
        return Bundle.model_validate(draft), verdict
    except ValidationError as e:
        for error in e.errors():
            where = "/".join(str(part) for part in error["loc"]) or "bundle"
            verdict.fail("schema", f"{where}: {error['msg']}")
        return None, verdict


def gate(db: Session, study: Study, project: Project) -> Gated:
    """Every check a draft must pass before it can be submitted.

    Changes no row of its own, but fills an unfilled project, which commits `db`'s
    open transaction.
    """
    bundle, verdict = _parse(study.bundle)
    profile = profile_for_project(project)
    if bundle is None:
        return Gated(None, profile, verdict)

    if project.model_id is not None and project.model_id != bundle.model:
        verdict.fail(
            "model-mismatch",
            f"bundle model '{bundle.model}' but the project's model is "
            f"'{project.model_id}'",
        )

    if not has_source(project):
        verdict.fail("no-source", no_source_detail(project))
        return Gated(bundle, profile, verdict)

    if is_unfilled(project):
        fill_project(db, project)
    model_root = project_dir(project)
    layout = profile.config if profile is not None else GENERIC_CONFIG
    default_cfg = load_default_config(
        model_root, layout, profiled=profile is not None, verdict=verdict
    )
    schema = load_default_schema(model_root, layout, verdict)
    code = WorkflowCode(model_root)
    if code.oversized:
        refuse_oversized(verdict)
        return Gated(bundle, profile, verdict)
    edits = WorkflowEdits(project, study.workflow_base, code, verdict)
    consumers = code.readers if model_root.is_dir() else None
    cards = knowledge_for(project.model_id) if project.model_id is not None else None

    reference = resolve_reference(bundle.reference, bundle.model, model_root)
    config = reference.run.config if reference and reference.run else None
    run_dir = None
    if model_root.is_dir():
        # `check_bundle` judges the key that makes folding raise ValueError.
        with contextlib.suppress(ValueError):
            try:
                if profile is None:
                    # No folder to derive, but `build_run_spec` reads this config.
                    defaults = checked_config(model_root, "", GENERIC_CONFIG)
                    folded = fold_config(None, bundle, config, defaults)
                    checked_config(model_root, dump_config(folded), GENERIC_CONFIG)
                else:
                    run_dir = run_folder(
                        model_root, profile, fold_config(profile, bundle, config)
                    )
            except UnprocessableError as e:
                if "config-default-unparseable" not in {
                    finding.code for finding in verdict.findings
                }:
                    verdict.fail("config-unparseable", str(e))

    specs = study.specs or {}
    verdict.merge(
        check_bundle(
            bundle,
            prior_run_ids=prior_run_ids(db, study.id),
            schema=schema,
            default_cfg=default_cfg,
            consumers=consumers,
            settled={key: entry["value"] for key, entry in specs.items()},
            cards=cards,
            workflow_sha=current_workflow(project).sha,
            reference=reference,
            run_dir=run_dir,
            newly_read=edits.newly_reading,
            newly_quoted=edits.newly_quoting,
        )
    )
    verdict.merge(check_specs(specs, "pre-bundle", profile))
    return Gated(bundle, profile, verdict, reference)


__all__ = ["Gated", "gate"]
