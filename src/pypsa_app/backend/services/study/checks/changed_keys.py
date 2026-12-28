"""The key check of a study run: the config keys that differ from the reference."""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from functools import partial
from itertools import islice
from typing import TYPE_CHECKING, Any

import yaml

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.schemas.study import Verdict
from pypsa_app.backend.services.study.checks.config_static import (
    check_key,
    consumer_name,
    declares_key,
    grep_consumers,
    is_workflow_code,
    schema_nodes,
    token_pattern,
)
from pypsa_app.backend.services.study.gate import (
    load_default_config,
    load_default_schema,
)
from pypsa_app.backend.services.study.leftovers import (
    workflow_baseline,
    workflow_edits,
)
from pypsa_app.backend.workdir.git import show_file
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import (
    MISSING,
    base_config,
    base_layers,
    changed_leaves,
    deep_get,
    deep_merge,
    is_oversized,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workflows.profile import WorkflowProfile

logger = logging.getLogger(__name__)

# What opens and ends the header of a loop or comprehension.
_LOOP_WORD = re.compile(r"(?P<for>\bfor\s)|(?P<in>(?<=\s)in\s)|[:\n]")
# The block and its aliases one file is searched for. Each costs a pass over the file.
_MAX_NAMES = 20


def changed_keys(
    reference: Mapping[Any, Any], study: Mapping[Any, Any]
) -> list[tuple[str, Any]]:
    """Return the dotted key and value of every leaf of `study` that differs.

    A key holding a dot has no dotted address, so its parent stands for it.
    """
    changed: dict[str, Any] = {}
    for path, _, value in changed_leaves(study, reference):
        parts = [str(part) for part in path]
        cut = next((i for i, part in enumerate(parts) if "." in part), None)
        if cut == 0:
            changed[parts[0]] = study[path[0]]
        elif cut is not None:
            parent = ".".join(parts[:cut])
            changed[parent] = deep_get(study, parent)
        else:
            changed[".".join(parts)] = value
    return list(changed.items())


def _misdotted_keys(
    changed: Iterable[tuple[Any, ...]],
    default_cfg: Mapping[str, Any] | None,
    schema: dict[str, Any] | None,
) -> list[str]:
    """Return the nested keys that hold a dot where the workflow nests blocks.

    A dotted key the default config itself holds is a real one.
    """
    found: dict[str, None] = {}
    for path in changed:
        cut = next(
            (i for i, p in enumerate(path) if isinstance(p, str) and "." in p), 0
        )
        if cut == 0:
            continue
        node: Any = default_cfg
        for part in path[: cut + 1]:
            node = node.get(part, MISSING) if isinstance(node, dict) else MISSING
        dotted = ".".join(str(part) for part in path[: cut + 1])
        if node is MISSING and (
            deep_get(default_cfg, dotted) is not MISSING
            or (schema is not None and declares_key(schema, dotted))
        ):
            found[path[cut]] = None
    return list(found)


def check_changed_keys(
    project: Project,
    profile: WorkflowProfile | None,
    reference: Mapping[str, Any],
    study: Mapping[str, Any],
) -> Verdict:
    """Check the keys the study config changes against the reference config.

    Both are merged over the checkout's own config, and the edited checkout is
    what gets read. A key the schema or defaults lack passes when a workflow edit
    reads it anew.
    """
    verdict = Verdict(checker="config-static")
    model_root = project_dir(project)
    layout = profile.config if profile is not None else GENERIC_CONFIG
    default_cfg = load_default_config(
        model_root, layout, profiled=profile is not None, verdict=verdict
    )
    schema = load_default_schema(model_root, layout, verdict)
    try:
        # Ahead of `base_config`, which merges them.
        if any(map(is_oversized, base_layers(model_root, layout))):
            verdict.fail(
                "config-too-large",
                "the checkout's config is too large with its aliases written out",
            )
            return verdict
        base = base_config(model_root, layout)
    except (OSError, ValueError, yaml.YAMLError) as e:
        # The text of `e` can hold a host path or a line of a linked file.
        verdict.fail(
            "config-unparseable",
            f"the checkout's config could not be read as YAML ({type(e).__name__})",
        )
        return verdict
    merged = deep_merge(base, study)
    consumers = partial(grep_consumers, model_root) if model_root.is_dir() else None
    edited: list[str] | None = None

    compared = deep_merge(base, reference)
    leaves = (path for path, _, _ in changed_leaves(merged, compared))
    for key in _misdotted_keys(leaves, default_cfg, schema):
        _refuse_dotted(verdict, key)
    for key, value in changed_keys(compared, merged):
        if "." in key and key in merged:
            _refuse_dotted(verdict, key)
            continue
        checked = Verdict(checker=verdict.checker)
        check_key(
            "config",
            key,
            value,
            default_cfg=default_cfg,
            schema=schema,
            consumers=consumers,
            verdict=checked,
        )
        if any(f.code == "key-not-in-schema" for f in checked.findings):
            if edited is None:
                edited = _edited_code(project, verdict)
            new = _undeclared_names(key, default_cfg, schema)
            if files := _newly_reading(project, model_root, edited, key, new):
                verdict.ok(
                    "key-read-by-edit",
                    f"config: '{key}' is read by the edited {files[0]}",
                )
                continue
        verdict.merge(checked)
    return verdict


def _refuse_dotted(verdict: Verdict, key: str) -> None:
    verdict.fail(
        "dotted-key",
        f"config: '{key}' is one key containing a dot, which nothing reads: nest it",
    )


def _edited_code(project: Project, verdict: Verdict) -> list[str]:
    """Return the edited workflow code files, none when they cannot be listed."""
    try:
        edits = workflow_edits(project)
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
        return []
    return [path for path in edits if is_workflow_code(path)]


def _undeclared_names(
    key: str, default_cfg: dict[str, Any] | None, schema: dict[str, Any] | None
) -> list[str]:
    """Return the names in `key` from the first segment the workflow does not declare.

    A year is no name, a script looks it up.
    """

    def declared(dotted: str) -> bool:
        if schema is not None:
            return bool(schema_nodes(schema, dotted, default_cfg))
        return deep_get(default_cfg, dotted) is not MISSING

    parts = key.split(".")
    last = len(parts) - 1
    first = next(
        (i for i in range(last) if not declared(".".join(parts[: i + 1]))), last
    )
    return [p for p in parts[first:] if not p.lstrip("-").isdigit()]


def _loop_sources(source: str) -> list[tuple[int, int]]:
    """Return the spans behind the `in` of each `for`, up to the colon or line end.

    A single pass, as no pattern finds them in linear time.
    """
    spans = []
    looping, start = False, None
    for match in _LOOP_WORD.finditer(source):
        if match["for"]:
            looping = True
        elif match["in"]:
            if looping and start is None:
                start = match.end()
        else:
            if start is not None:
                spans.append((start, match.start()))
            looping, start = False, None
    if start is not None:
        spans.append((start, len(source)))
    return spans


def _reads_entries(source: str, block: str) -> bool:
    """Whether `source` loops over `block` or looks an entry up by a variable.

    Its entries are data then, which code never spells out. A name the block is
    assigned to counts for it.

    `source` is written in the project's VM and `re` holds the GIL, so every step
    here takes time linear in its length.
    """
    # Possessive, so a literal subscript behind the block is never skipped.
    read = r"""['"]?+(?:,[^()\n]{0,200}+\))?+\]?+\)?+"""

    def use(name: str) -> str:
        return token_pattern(name).pattern + read

    alias = rf"^[ \t]*(\w+)[ \t]*=[^=\n]*?{use(block)},?[ \t]*(?:#.*)?$"
    names = dict.fromkeys([block, *re.findall(alias, source, re.MULTILINE)])
    loops = _loop_sources(source)
    for name in islice(names, _MAX_NAMES):
        if re.search(
            rf"{use(name)}(?:\.(?:items|keys|values)\(|\[[A-Za-z_]|\.get\([A-Za-z_])",
            source,
        ):
            return True
        for match in re.finditer(rf"{use(name)}(?!\s*[\[.])", source):
            at = bisect_right(loops, (match.start(), len(source))) - 1
            if at >= 0 and match.start() < loops[at][1]:
                return True
    return False


def _newly_reading(
    project: Project, model_root: Path, edited: list[str], key: str, new: list[str]
) -> list[str]:
    """Return the edited files that read `key` and did not at the baseline.

    Such a file names the leaf, and either one of the undeclared segments `new` for
    the first time, or the leaf more often than before along with the block above it.
    A file also counts when it newly reads the entries of the undeclared block above
    the leaf as data.
    """
    baseline = workflow_baseline(project) if edited else None
    if baseline is None:
        return []
    leaf = consumer_name(key)
    block = key.rpartition(f".{leaf}")[0].rpartition(".")[2]

    def reads_anew(path: str) -> bool:
        text = (model_root / path).read_text(errors="ignore")
        before = show_file(project, baseline, path) or ""

        def count(name: str, source: str) -> int:
            return len(token_pattern(name).findall(source))

        if (
            block in new
            and _reads_entries(text, block)
            and not _reads_entries(before, block)
        ):
            return True
        if not count(leaf, text):
            return False
        if any(count(name, text) and not count(name, before) for name in new):
            return True
        return bool(
            block and count(block, text) and count(leaf, text) > count(leaf, before)
        )

    return [p for p in edited if (model_root / p).is_file() and reads_anew(p)]
