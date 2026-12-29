"""The study's wire shapes: the verdict family, specs entries and the bundle contract.

The bundle is config-only, what it names is what executes. Every class refuses
undeclared keys, so a misplaced block fails at the tool boundary.
"""

from typing import Annotated, Any, Literal, get_args
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from contextgraph import Fields
from knowledge import VerifyStage
from pypsa_app.backend.models import RunJobCauseClass

__all__ = [
    "Bundle",
    "ConfigChange",
    "Finding",
    "Invocation",
    "Justification",
    "Level",
    "RunJobCauseClass",
    "SpecsEntry",
    "SpecsResult",
    "Stage",
    "StudyCheck",
    "StudyVerdict",
    "Trigger",
    "Verdict",
    "VerifyNetwork",
    "VerifyTemplate",
    "VersionAnchor",
]

# `unchecked` neither passes nor fails: what it is about could not be read.
Level = Literal["pass", "warn", "fail", "skip", "unchecked"]
# Which phase of the study a check runs at.
Stage = Literal["scoping", "pre-bundle", "post-oracle"]
# How a submitted run settles.
StudyVerdict = Literal["pass", "fail", "transient", "infra-error"]

_LEVELS: tuple[Level, ...] = get_args(Level)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(_Strict):
    """One reported line: a level, a stable code, and a human message."""

    level: Level
    code: str
    msg: str


class Verdict(_Strict):
    """One checker's findings. FAIL-level findings are what fails the run."""

    checker: str
    findings: list[Finding] = Field(default_factory=list)

    def ok(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="pass", code=code, msg=msg))

    def warn(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="warn", code=code, msg=msg))

    def fail(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="fail", code=code, msg=msg))

    def skip(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="skip", code=code, msg=msg))

    def unchecked(self, code: str, msg: str) -> None:
        self.findings.append(Finding(level="unchecked", code=code, msg=msg))

    def merge(self, other: "Verdict") -> None:
        """Absorb another verdict's findings, keeping this one's checker name."""
        self.findings.extend(other.findings)

    @property
    def failed(self) -> bool:
        return any(finding.level == "fail" for finding in self.findings)

    @property
    def passed(self) -> bool:
        return all(f.level not in ("fail", "unchecked") for f in self.findings)

    def fail_lines(self) -> str:
        """Zygon's report format: one line per failure, then a count summary."""
        lines = [
            f"[FAIL] {finding.code}: {finding.msg}"
            for finding in self.findings
            if finding.level == "fail"
        ]
        counts = dict.fromkeys(_LEVELS, 0)
        for finding in self.findings:
            counts[finding.level] += 1
        summary = f"-- {self.checker}: " + ", ".join(
            f"{counts[level]} {level}" for level in _LEVELS
        )
        lines.append(summary)
        return "\n".join(lines)


class SpecsEntry(_Strict):
    """One settled key: the agreed value and the one-line reason for it."""

    value: Any = None
    why: str = ""


class Justification(_Strict):
    """The cookbook grounding: which card justifies a change."""

    book: str = Field(min_length=1)
    card: str = Field(min_length=1)


class VersionAnchor(_Strict):
    """The model submodule commit the bundle was authored against."""

    ref: str = Field(min_length=1)
    date: str = Field(min_length=1)


class VerifyNetwork(_Strict):
    """One network artifact a bundle's run must collect for post-run checks."""

    stage: VerifyStage
    path: str = Field(min_length=1)


_MAX_TEMPLATES = 100
_MAX_TEMPLATE_CHARS = 512

_Template = Annotated[str, Field(min_length=1, max_length=_MAX_TEMPLATE_CHARS)]


def _refuse_dash(target: str) -> str:
    if target.startswith("-"):
        msg = "a target may not start with a dash"
        raise ValueError(msg)
    return target


# A target goes on the snakemake command line, where a dash starts an option.
_Target = Annotated[_Template, AfterValidator(_refuse_dash)]


class VerifyTemplate(VerifyNetwork):
    """A verify network as an invocation names it, its path not yet rendered."""

    path: _Template


class Invocation(_Strict):
    """Extra workflow heads a bundle's run must build, beyond the model's profile.

    `targets` and `replace_verify_networks` replace the profile's lists, the
    other two extend them.
    """

    targets: list[_Target] | None = Field(default=None, max_length=_MAX_TEMPLATES)
    extra_targets: list[_Target] = Field(
        default_factory=list, max_length=_MAX_TEMPLATES
    )
    verify_networks: list[VerifyTemplate] = Field(
        default_factory=list, max_length=_MAX_TEMPLATES
    )
    replace_verify_networks: list[VerifyTemplate] | None = Field(
        default=None, max_length=_MAX_TEMPLATES
    )


class Trigger(_Strict):
    """What prompted a submission after the first: which prior run it follows."""

    kind: Literal["refinement", "sensitivity"]
    prior_run_id: UUID
    observed: str = ""


type ConfigValue = (
    str | int | float | bool | list[ConfigValue] | dict[str, ConfigValue] | None
)
"""Any JSON value. The config checker caps the changed keys and their length."""


class ConfigChange(_Strict):
    """One config write: a dotted key, its new value, and the card that justifies it."""

    kind: Literal["config"] = "config"
    key: str = Field(min_length=1)
    value: ConfigValue
    old_value: ConfigValue = None
    justified_by: Justification


class Bundle(_Strict):
    """The full contract a run executes: config changes onto the model's base config.

    `reference` names a Katalog run. Its config is folded between the base
    config and the changes, so the run differs from it only by what is stated here.
    """

    model: str = Field(min_length=1)
    version_anchor: VersionAnchor
    reference: str | None = Field(default=None, min_length=1)
    invocation: Invocation | None = None
    trigger: Trigger | None = None
    changes: list[ConfigChange] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_write_per_key(self) -> "Bundle":
        seen: set[str] = set()
        for change in self.changes:
            if change.key in seen:
                msg = (
                    f"duplicate change for key '{change.key}': "
                    "one write per key, there is no fold"
                )
                raise ValueError(msg)
            seen.add(change.key)
        return self


class SpecsResult(_Strict):
    """The specs entries at a stage and the verdict on them."""

    stage: Stage
    specs: dict[str, SpecsEntry]
    verdict: Verdict


class StudyCheck(_Strict):
    """Every check at the current stage: the specs, and the bundle once one exists."""

    stage: Stage
    specs: Verdict
    bundle: Verdict | None
    passed: bool


class Fix(Fields):
    """A config change a subagent applied."""

    file: str
    key: str
    old_value: str = ""
    new_value: str
    why: str


class ReviewFinding(Fields):
    """One problem the bundle reviewer found, as reported and as stored.

    `target` is a change key or `"frame"`, `evidence` a checkout `path:line` or
    a card id.
    """

    severity: Literal["blocking", "advisory"]
    target: str
    problem: str
    evidence: str
    fix: Fix | None = None


class BundleReview(_Strict):
    """The reviewer's complete verdict on one bundle."""

    findings: list[ReviewFinding] = Field(default_factory=list)
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str
    outcome: Literal["reviewed"] = "reviewed"
