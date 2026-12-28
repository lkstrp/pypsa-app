"""Reference checks: the registered run a bundle starts from.

A bundle may name one registered run as its reference. The run's config is
then folded under the bundle's changes, so the new run differs from the
reference only by what the bundle states. Every failure lands on the returned
Verdict, never raised past this module.
"""

from collections.abc import Callable
from typing import Any, Protocol

from knowledge import KnowledgeError, anchor_matches
from knowledge.runs import RunEntry
from pypsa_app.backend.schemas.study import Verdict


class RunResolver(Protocol):
    """The loaded knowledge for one model: its registered runs and their configs."""

    def run(self, name: str) -> RunEntry:
        """One registered run, raising `KnowledgeError`."""
        ...

    def runs(self) -> list[RunEntry]:
        """Every registered run of the model."""
        ...

    def run_config_mapping(self, name: str) -> dict[str, Any]:
        """Return the config file content one registered run was solved with."""
        ...


def first_file(run: RunEntry) -> str | None:
    """Return the run's solved file of its first horizon, or its first file."""
    dated = [f for f in run.files if f.horizon is not None]
    if dated:
        return min(dated, key=lambda f: f.horizon or 0).path
    return run.files[0].path if run.files else None


def reference_config(
    reference: str | None, runs: RunResolver | None
) -> dict[str, Any] | None:
    """Return the config mapping of the bundle's reference run.

    The result is None when it has none or it does not resolve (`check_reference`
    says why).
    """
    if reference is None or runs is None:
        return None
    try:
        return runs.run_config_mapping(reference)
    except KnowledgeError:
        return None


def _check_named(
    reference: str,
    runs: RunResolver,
    workflow_sha: str | None,
    in_project: Callable[[str], bool],
    verdict: Verdict,
) -> None:
    try:
        run = runs.run(reference)
        runs.run_config_mapping(reference)
    except KnowledgeError as e:
        verdict.fail("reference-unknown", f"reference '{reference}': {e}")
        return
    if run.status != "solved":
        verdict.fail(
            "reference-not-solved",
            f"reference '{reference}' is {run.status}, not solved -- name a "
            "solved registered run",
        )
        return
    verdict.ok("reference-resolved", f"reference '{reference}' is a solved run")
    path = first_file(run)
    if path is not None and not in_project(path):
        verdict.fail(
            "reference-not-attached",
            f"reference '{reference}': {path} is not in the project -- the "
            "run's solved files have to be there first",
        )
    ref = run.workflow_ref
    if ref and workflow_sha and not anchor_matches(ref, workflow_sha):
        verdict.warn(
            "reference-pin-mismatch",
            f"reference '{reference}' was solved at {ref[:8]} but the project "
            f"checkout is {workflow_sha[:8]} -- the two runs differ by more "
            "than the bundle",
        )


def check_reference(
    reference: str | None,
    *,
    runs: RunResolver | None,
    workflow_sha: str | None,
    in_project: Callable[[str], bool],
    run_dir: str | None,
) -> Verdict:
    """Check the reference resolves and the new run has a folder of its own.

    The reference resolves, its files are in the project, and the new run writes
    to a folder of its own. `run_dir` is the folded config's run folder.
    """
    verdict = Verdict(checker="reference")
    if reference is not None and runs is None:
        verdict.fail(
            "reference-unknown",
            f"reference '{reference}': no knowledge base covers this workflow",
        )
        return verdict
    if runs is None:
        return verdict
    if reference is not None:
        _check_named(reference, runs, workflow_sha, in_project, verdict)
    folder = (run_dir or "").strip("/")
    if not folder:
        return verdict
    try:
        taken = {run.id for run in runs.runs()}
    except KnowledgeError as e:
        verdict.fail("run-registry-unreadable", f"registered runs: {e}")
        return verdict
    if folder in taken:
        verdict.fail(
            "run-name-taken",
            f"the run would write to the folder of the registered run "
            f"'{folder}' -- give it a run name of its own",
        )
    return verdict
