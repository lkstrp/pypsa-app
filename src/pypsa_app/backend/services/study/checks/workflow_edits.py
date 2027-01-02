"""The workflow code files a study edited, and what they newly read."""

from __future__ import annotations

import logging
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from pypsa_app.backend.errors import OutputLimitError
from pypsa_app.backend.services.study.checks.config_static import consumer_name
from pypsa_app.backend.services.study.checks.workflow_code import (
    MAX_CODE_SIZE,
    SourceText,
    WorkflowCode,
    is_workflow_code,
    refuse_oversized,
)
from pypsa_app.backend.services.study.leftovers import (
    workflow_baseline,
    workflow_edits,
)
from pypsa_app.backend.workdir.git import resolve_ref, show_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.study import Verdict

logger = logging.getLogger(__name__)


class _EditedFile(NamedTuple):
    """An edited workflow code file, now and at the baseline."""

    path: str
    now: SourceText
    before: SourceText


def _edit_baseline(project: Project, workflow_base: str | None) -> str | None:
    # Without the suffix a full hash resolves even when its commit is gone.
    if workflow_base and resolve_ref(project, f"{workflow_base}^{{commit}}"):
        return workflow_base
    return workflow_baseline(project)


class WorkflowEdits:
    """The edited workflow code files of one key check, listed on first use.

    Edits count from `workflow_base` while that commit resolves, else from the
    workflow baseline. A list that cannot be made fails `verdict`.
    """

    def __init__(
        self,
        project: Project,
        workflow_base: str | None,
        code: WorkflowCode,
        verdict: Verdict,
    ) -> None:
        """List nothing until the first key needs an edit."""
        self._project = project
        self._workflow_base = workflow_base
        self._code = code
        self._verdict = verdict

    @cached_property
    def _files(self) -> list[_EditedFile]:
        """The edited files that still exist.

        Empty when they cannot be listed or there is no baseline.
        """
        project, verdict = self._project, self._verdict
        baseline, edits = None, []
        try:
            baseline = _edit_baseline(project, self._workflow_base)
            if baseline is not None:
                edits = workflow_edits(project, baseline)
        except Exception:
            logger.warning(
                "Listing workflow edits failed",
                exc_info=True,
                extra={"project_id": str(project.id)},
            )
            verdict.fail(
                "workflow-edits-unknown",
                "the workflow edits could not be listed, so a key only an edit reads "
                "is refused",
            )
        if baseline is None:
            return []
        edited, held = [], 0
        for path in edits:
            if not is_workflow_code(path) or (now := self._code.source(path)) is None:
                continue
            try:
                before = show_file(project, baseline, path) or ""
            except OutputLimitError:
                refuse_oversized(verdict)
                return []
            held += len(before)
            if held > MAX_CODE_SIZE:
                refuse_oversized(verdict)
                return []
            edited.append(_EditedFile(path, now, SourceText(before)))
        return edited

    def newly_quoting(self, key: str) -> str | None:
        """Return an edited file that holds `key` as a string and did not before."""
        quoting = (
            file.path
            for file in self._files
            if file.now.quotes(key) and not file.before.quotes(key)
        )
        return next(quoting, None)

    def newly_reading(self, key: str, new: list[str]) -> str | None:
        """Return an edited file that reads `key` and did not at the baseline.

        Such a file names the leaf, and either one of the undeclared segments `new`
        for the first time, or the leaf more often than before along with the block
        above it. A file also counts when it newly reads the entries of the
        undeclared block above the leaf as data.
        """
        leaf = consumer_name(key)
        block = key.rpartition(f".{leaf}")[0].rpartition(".")[2]

        def reads_anew(now: SourceText, before: SourceText) -> bool:
            if (
                block in new
                and now.reads_entries(block)
                and not before.reads_entries(block)
            ):
                return True
            if not now.count(leaf):
                return False
            if any(now.count(name) and not before.count(name) for name in new):
                return True
            return now.count(block) > 0 and now.count(leaf) > before.count(leaf)

        return next((f.path for f in self._files if reads_anew(f.now, f.before)), None)
