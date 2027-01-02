"""The workflow's declared layout: a root ``workdir-layout.yaml`` (``keep``).

Every failure is a 422 naming the file and the key, never a filesystem path.
"""

from __future__ import annotations

import yaml
from pydantic import BaseModel, ConfigDict

from boundedyaml import YamlBudgetError, load_yaml
from pypsa_app.backend.errors import UnprocessableError

LAYOUT_FILE = "workdir-layout.yaml"
LAYOUT_MAX_BYTES = 64 * 1024
_LIST_KEYS = ("keep",)


class WorkflowLayout(BaseModel):
    """What the workflow declares."""

    model_config = ConfigDict(extra="forbid")

    keep: list[str] = []


def parse_layout(text: str) -> WorkflowLayout:
    """Parse the file's text. An empty file is a declared, empty layout."""
    try:
        data = load_yaml(text, max_bytes=LAYOUT_MAX_BYTES)
    except YamlBudgetError as e:
        msg = f"{LAYOUT_FILE}: {e}"
        raise UnprocessableError(msg) from e
    except yaml.YAMLError as e:
        msg = f"{LAYOUT_FILE} is not valid YAML"
        raise UnprocessableError(msg) from e
    if data is None:
        return WorkflowLayout()
    if not isinstance(data, dict):
        msg = f"{LAYOUT_FILE} must be a mapping"
        raise UnprocessableError(msg)
    for key, value in data.items():
        if key not in _LIST_KEYS:
            msg = f"{LAYOUT_FILE}: unknown key {key!r}"
            raise UnprocessableError(msg)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            msg = f"{LAYOUT_FILE}: {key!r} must be a list of strings"
            raise UnprocessableError(msg)
    return WorkflowLayout(**data)
