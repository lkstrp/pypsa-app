"""The pin set a batch runs under, and the key of one trial within it."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from console.llm import sim_config

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from console.config import ConsoleConfig
    from console.evals.branching import BranchStep
    from console.evals.personas import Persona

UNKNOWN = "unknown"
_LOCAL_SHA = re.compile(r"\+g([0-9a-f]+)")
_CONSOLE_DIR = Path(__file__).resolve().parents[2]


class Pins(BaseModel):
    """What a trial's result depends on besides the persona."""

    model_config = ConfigDict(frozen=True)

    app_commit: str
    assistant_models: dict[str, str]
    sim_model: str
    judge_model: str
    console_version: str


class Target(BaseModel):
    """What a batch would run against; None for a part the target did not report."""

    app_commit: str | None = None
    assistant_models: dict[str, str] | None = None
    sim_model: str | None = None
    judge_model: str | None = None


def models_label(models: Mapping[str, str]) -> str:
    """Return sorted `node=model` pairs joined by `,`, for display and grouping."""
    return ",".join(f"{node}={model}" for node, model in sorted(models.items()))


def parse_models_label(label: str | None) -> dict[str, str]:
    """Return the map a `models_label` wrote, empty for an empty or missing label."""
    if not label:
        return {}
    return dict(pair.split("=", 1) for pair in label.split(","))


@cache
def console_version() -> str:
    """Return the commit that last touched the console, else the package version."""
    try:
        done = subprocess.run(
            ["git", "log", "-1", "--format=%H", "--", "."],  # noqa: S607
            cwd=_CONSOLE_DIR,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        done = None
    sha = done.stdout.strip() if done is not None else ""
    if sha:
        return sha
    try:
        return metadata.version("pypsa-app-console")
    except metadata.PackageNotFoundError:
        return UNKNOWN


def commit_from_version(version: str | None) -> str | None:
    """Return the `+g<sha>` local part of the app's version string, else the string."""
    if not version:
        return None
    match = _LOCAL_SHA.search(version)
    return match.group(1) if match else version


def target_pins(version: dict[str, Any], config: ConsoleConfig) -> Target:
    """Return the four comparable pins a batch would run under.

    A part the version body does not report is None. The sim model resolves
    through `sim_config`.
    """
    reported = version.get("node_models") or {}
    models = {**{str(k): str(v) for k, v in reported.items()}, **config.node_models}
    sim = sim_config(config).sim_model
    return Target(
        app_commit=commit_from_version(version.get("version")),
        assistant_models=models or None,
        sim_model=sim,
        judge_model=config.judge_model or sim,
    )


def resolve_pins(version: dict[str, Any], config: ConsoleConfig) -> Pins:
    """`target_pins` with `unknown` for a gap, plus the console version."""
    target = target_pins(version, config)
    return Pins(
        app_commit=target.app_commit or UNKNOWN,
        assistant_models=target.assistant_models or {},
        sim_model=target.sim_model or UNKNOWN,
        judge_model=target.judge_model or UNKNOWN,
        console_version=console_version(),
    )


def trial_key(
    persona: Persona, pins: Pins, index: int, path: Sequence[BranchStep] = ()
) -> str:
    """sha256 over the drawn persona, pins, trial index and a branch leaf's path."""
    exclude = None if persona.branches else {"branches", "branch_budget"}
    payload: dict[str, Any] = {
        "persona": persona.model_dump(mode="json", exclude=exclude),
        "pins": pins.model_dump(mode="json"),
        "index": index,
    }
    if path:
        payload["path"] = [step.model_dump(mode="json") for step in path]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
