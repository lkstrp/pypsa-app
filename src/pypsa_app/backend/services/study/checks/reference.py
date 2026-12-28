"""Reference checks: the Katalog run a bundle starts from.

A bundle may name one run as its reference. The run's config is then folded
under the bundle's changes, so the new run differs from the reference only by
what the bundle states. Every failure lands on the returned Verdict, never
raised past this module.
"""

from dataclasses import dataclass
from pathlib import Path

from knowledge import anchor_matches
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.schemas.katalog import KatalogRun
from pypsa_app.backend.schemas.study import Verdict
from pypsa_app.backend.services.katalog.attached import (
    Standing,
    attached_run,
    standing,
)
from pypsa_app.backend.services.katalog.index import read_index


@dataclass(frozen=True)
class Reference:
    """A bundle's reference run.

    `run` is the entry beside the attached files, else the index's, and None when
    neither has a run of the model by that name. `note` says why `run` is None or
    the attached version is not current. `checked` is False when the attached
    entry could not be fetched, or neither the project nor the index could be read.
    """

    run: KatalogRun | None
    attached: bool
    standing: Standing
    note: str | None
    checked: bool


def _unchecked(note: str | None) -> Reference:
    return Reference(
        run=None, attached=False, standing=Standing.UNKNOWN, note=note, checked=False
    )


def resolve_reference(name: str | None, model: str, workdir: Path) -> Reference | None:
    """Return the reference `name` of a bundle of `model`, None without one."""
    if name is None:
        return None
    view = read_index()
    try:
        held = attached_run(workdir, name)
    except UnavailableError as exc:
        return _unchecked(exc.detail)
    if held is not None:
        run = held.run
        state, note = standing(held, view)
    elif view.index is None:
        return _unchecked(view.note)
    else:
        run = view.index.run(name)
        if run is None:
            note = "the Katalog does not list it"
            return Reference(
                run=None,
                attached=False,
                standing=Standing.UNLISTED,
                note=note,
                checked=True,
            )
        state, note = Standing.CURRENT, None
    if run.model != model:
        note = f"it is a run of model '{run.model}', not '{model}'"
        return Reference(
            run=None, attached=False, standing=state, note=note, checked=True
        )
    attached = held is not None and bool(held.files)
    return Reference(
        run=run, attached=attached, standing=state, note=note, checked=True
    )


def folder_taken(name: str | None, run_dir: str | None) -> str | None:
    """Return the problem of a run folder named like the reference `name`, or None."""
    if name is None or (run_dir or "").strip("/") != name:
        return None
    return (
        f"the run would write to a folder named like its reference '{name}' "
        "-- give it a run name of its own"
    )


def check_reference(
    reference: Reference | None,
    *,
    name: str | None,
    workflow_sha: str | None,
    run_dir: str | None,
) -> Verdict:
    """Check the reference resolves and the new run has a folder of its own.

    `run_dir` is the folded config's run folder.
    """
    verdict = Verdict(checker="reference")
    if reference is None or name is None:
        return verdict
    if problem := folder_taken(name, run_dir):
        verdict.fail("run-name-taken", problem)
    if not reference.checked:
        verdict.unchecked(
            "reference-unchecked",
            f"reference '{name}' could not be checked: {reference.note}",
        )
        return verdict
    run = reference.run
    if run is None:
        verdict.fail("reference-unknown", f"reference '{name}': {reference.note}")
        return verdict
    verdict.ok("reference-resolved", f"reference '{name}' is a Katalog run")
    if not reference.attached:
        verdict.fail(
            "reference-not-attached",
            f"reference '{name}': its solved files are not in the project -- "
            "attach it with attach_run",
        )
    if reference.standing not in (Standing.CURRENT, Standing.UNKNOWN):
        verdict.warn(
            f"reference-{reference.standing}",
            f"reference '{name}': the attached version {run.version} is "
            f"{reference.standing}: {reference.note}",
        )
    ref = run.source.commit
    if workflow_sha and not anchor_matches(ref, workflow_sha):
        verdict.warn(
            "reference-pin-mismatch",
            f"reference '{name}' was solved at {ref[:8]} but the project "
            f"checkout is {workflow_sha[:8]} -- the two runs differ by more "
            "than the bundle",
        )
    return verdict
