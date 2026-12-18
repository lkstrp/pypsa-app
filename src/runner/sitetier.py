"""Snakemake's between-workflow cache layout, built into the wrapper script.

The app imports only `tier_root`.

`tier_args` binds `--cache` to the `pypsa-app` storage plugin rooted at the tier root.
`objects` is shared across runs and `storage` is scoped per `job_id`, so a cancelled
run cannot leak.
"""

from __future__ import annotations

from pathlib import PurePosixPath

__all__ = [
    "INDEX_SUBDIR",
    "OUTPUT_CACHE_ENV",
    "STORAGE_SUBDIR",
    "objects_path",
    "output_cache_url",
    "storage_prefix_path",
    "tier_args",
    "tier_root",
]

STORAGE_SUBDIR = "storage"
OBJECTS_SUBDIR = "objects"
INDEX_SUBDIR = "index"
TMP_SUBDIR = "tmp"
# The tier's own directory inside a store, beside the store's `.views`.
TIER_DIRNAME = "tier"
OUTPUT_CACHE_ENV = "SNAKEMAKE_OUTPUT_CACHE"


def output_cache_url(host: str) -> str:
    """Return the `pypsa-app` storage plugin's query prefix for the store at `host`.

    The plugin appends `/<key><ext>`. An empty `host` keeps the bare scheme.
    """
    return f"pypsa-app://{host}"


def tier_root(store_dir: str) -> str:
    """Return the tier root inside `store_dir`.

    It is one directory so a run VM binds it whole.
    """
    return str(PurePosixPath(store_dir) / TIER_DIRNAME)


def objects_path(root: str) -> str:
    """Return the local tier's blob directory under `root`, shared by every run."""
    return str(PurePosixPath(root) / OBJECTS_SUBDIR)


def storage_prefix_path(site_tier: str, job_id: str) -> str:
    """Return the local-storage-prefix directory for one run, keyed by `job_id`."""
    return str(PurePosixPath(site_tier) / STORAGE_SUBDIR / job_id)


def tier_args(root: str, job_id: str) -> list[str]:
    """Return the snakemake CLI flags that bind the output cache to the tier.

    The tier is at `root`.
    """
    return [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(root, job_id),
        "--storage-pypsa-app-root",
        root,
    ]
