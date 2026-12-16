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

if TYPE_CHECKING:
    from collections.abc import Sequence

    from console.evals.branching import BranchStep
    from console.evals.personas import Persona

UNKNOWN = "unknown"
_LOCAL_SHA = re.compile(r"\+g([0-9a-f]+)")
_CONSOLE_DIR = Path(__file__).resolve().parents[2]


class Pins(BaseModel):
    """What a trial's result depends on besides the persona."""

    model_config = ConfigDict(frozen=True)

    app_commit: str
    assistant_model: str
    sim_model: str
    judge_model: str
    console_version: str


@cache
def console_version() -> str:
    """The commit that last touched the console, else the package version."""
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
    """The `+g<sha>` local part of the app's version string, else the string."""
    if not version:
        return None
    match = _LOCAL_SHA.search(version)
    return match.group(1) if match else version


def resolve_pins(
    *,
    version: dict[str, Any],
    app_commit_flag: str | None,
    checkout_sha: str | None,
    assistant_model_flag: str | None,
    settings_model: str | None,
    sim_model: str,
    judge_model: str | None,
) -> Pins:
    """Each pin from its first source: the flag or settings, then the version body."""
    models = version.get("agent_models") or []
    return Pins(
        app_commit=app_commit_flag
        or checkout_sha
        or commit_from_version(version.get("version"))
        or UNKNOWN,
        assistant_model=assistant_model_flag
        or settings_model
        or (str(models[0]) if models else UNKNOWN),
        sim_model=sim_model,
        judge_model=judge_model or sim_model,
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
