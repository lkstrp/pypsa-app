"""The record a run folder holds: what was run, in which image, on which data."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from itertools import takewhile
from typing import TYPE_CHECKING

import yaml

from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import run_config_path
from runner.snakemake_args import targets

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import ComputeBackendRow
    from pypsa_app.backend.services.runs.inputs import InputFile

logger = logging.getLogger(__name__)

_IMAGE_TIMEOUT = 5
# What JSON leaves raw and YAML refuses or reads as a line break.
_NOT_YAML = re.compile(
    "[\\x7f-\\x9f\\u2028\\u2029\\ud800-\\udfff\\ufeff\\ufffe\\uffff]"
)


async def guest_image(row: ComputeBackendRow, project_id: uuid.UUID) -> str | None:
    """Return the digest of the image a run on `row` uses, None without one."""
    try:
        backend = resolve_backend(row, project_id)
        try:
            if (
                not backend.shares_storage
                or settings.resolved_exec_runtime != "microvm"
            ):
                return None
            health = await asyncio.wait_for(backend.health(), _IMAGE_TIMEOUT)
        finally:
            await backend.stop()
    except Exception:
        logger.warning(
            "The guest image of backend %s is unknown", row.name, exc_info=True
        )
        return None
    if health.image_digest is None:
        logger.warning("Backend %s reported no guest image", row.name)
    return health.image_digest


def render_record(
    *,
    run_id: uuid.UUID,
    name: str,
    args: list[str],
    with_config: bool,
    config_source: str | None,
    image: str | None,
    inputs: list[InputFile],
) -> str:
    """Return the record as YAML, one line of JSON per input."""
    config = ["--configfile", run_config_path(run_id)] if with_config else []
    leading = list(takewhile(lambda arg: not arg.startswith("-"), args))
    # `--configfile` takes every bare word after it, so leading targets go first.
    command = ["snakemake", *leading, *config, *args[len(leading) :]]
    head = yaml.safe_dump(
        {
            "id": str(run_id),
            "name": name,
            "command": shlex.join(command),
            "targets": targets(args),
            "snakemake_args": args,
            "config_source": config_source,
            "image": image,
        },
        sort_keys=False,
        width=float("inf"),
    )
    if not inputs:
        return f"{head}inputs: []\n"
    return head + "inputs:\n" + "".join(f"- {_line(item)}\n" for item in inputs)


def _line(item: InputFile) -> str:
    if item.reason is None:
        entry = {"path": item.path, "size": item.size, "sha256": item.hash}
    else:
        entry = {"path": item.path, "reason": item.reason}
    text = json.dumps(entry, ensure_ascii=False)
    return _NOT_YAML.sub(lambda found: f"\\u{ord(found[0]):04x}", text)
