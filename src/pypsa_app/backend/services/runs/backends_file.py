"""Parses `runs.backends_file` (backends.yaml) into typed backend specs.

Pure parsing only, nothing here talks to the database. Each entry is validated
by the settings model of the kind its `type` names.
"""

import logging
from pathlib import Path
from typing import cast

import yaml
from pydantic import ValidationError

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.runs.compute.kinds.local import RESERVED_LOCAL_NAME
from pypsa_app.backend.services.runs.compute.kinds.registry import file_kinds
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import SlurmSshBackendSpec

logger = logging.getLogger(__name__)


def _parse_entry(path: Path, index: int, raw: object) -> SlurmSshBackendSpec:
    if not isinstance(raw, dict):
        msg = f"{path}: entry {index} must be a mapping"
        raise UnavailableError(msg)

    entry_type = raw.get("type")
    models = {kind.name: kind.spec for kind in file_kinds()}
    model = models.get(entry_type) if isinstance(entry_type, str) else None
    if model is None:
        name = raw.get("name", "?")
        msg = f"{path}: entry {index} ({name!r}) has unknown type {entry_type!r}"
        raise UnavailableError(msg)

    try:
        return cast("SlurmSshBackendSpec", model.model_validate(raw))
    except ValidationError as exc:
        msg = f"{path}: entry {index} ({raw.get('name', '?')!r}) is invalid: {exc}"
        raise UnavailableError(msg) from exc


def load_backends_file(path: Path) -> list[SlurmSshBackendSpec]:
    """Parse `path` into backend specs. A missing file is not an error.

    Raises `UnavailableError` for a document that is not a mapping, a
    missing `backends` key, an unknown `type`, an unknown field, a duplicate
    `name`, or the reserved name `local`.
    """
    if not path.exists():
        logger.info("Backends file %s not found, no backends configured", path)
        return []

    try:
        doc = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        msg = f"{path}: invalid YAML ({exc})"
        raise UnavailableError(msg) from exc

    if not isinstance(doc, dict):
        msg = f"{path}: must be a mapping with a top-level 'backends' key"
        raise UnavailableError(msg)
    if "backends" not in doc:
        msg = f"{path}: missing top-level 'backends' key"
        raise UnavailableError(msg)

    raw_entries = doc["backends"]
    if not isinstance(raw_entries, list):
        msg = f"{path}: 'backends' must be a list"
        raise UnavailableError(msg)

    specs: list[SlurmSshBackendSpec] = []
    seen_names: set[str] = set()
    for index, raw in enumerate(raw_entries):
        spec = _parse_entry(path, index, raw)

        if spec.name == RESERVED_LOCAL_NAME:
            msg = f"{path}: entry {index} uses the reserved name 'local'"
            raise UnavailableError(msg)
        if spec.name in seen_names:
            msg = f"{path}: duplicate backend name {spec.name!r}"
            raise UnavailableError(msg)
        seen_names.add(spec.name)
        specs.append(spec)

    defaults = [spec.name for spec in specs if spec.default]
    if len(defaults) > 1:
        msg = f"{path}: more than one entry marked default: {', '.join(defaults)}"
        raise UnavailableError(msg)

    return specs
