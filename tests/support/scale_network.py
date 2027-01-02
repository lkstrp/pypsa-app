"""Full-year records for the statistics scale gate and the benchmarks.

The `eur-validation-run` network, pinned in `tests/fixtures/networks/remote.toml`, is a
solved PyPSA-Eur network on 24 snapshots, each weighing 365 h. The scale record
tiles it to 8760 hourly snapshots with unit weightings and no noise, so every
series is its 24-step pattern repeated 365 times: about 280M series cells, the
size of a real full-resolution record. Nothing is solved, the tiled
outputs are the seed's own. A caller can ask for fewer, longer snapshots, each
weighing its length in hours, which is what the network-page benchmark does.

Writing the record takes minutes, so `scale_record` builds it once into a cache
directory keyed on the seed's pinned hash, `pypsa.__version__`, the datarecord
build and, off the default, the snapshots and their weight: a repeat run reuses
it, and a new seed or version builds a fresh one.
"""

from __future__ import annotations

import json
from importlib.metadata import distribution, version
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pypsa

from tests.recordstats.networks import exportable, write_record_dir
from tests.support.remote_networks import pinned_sha256, remote_network

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

__all__ = [
    "SCALE_SNAPSHOTS",
    "SEED_KEY",
    "build_scale_network",
    "scale_key",
    "scale_record",
    "scale_record_fixture",
]

SEED_KEY = "eur-validation-run"
SCALE_SNAPSHOTS = 8760
# Bump when the tiling below changes what it writes, so old caches are not reused.
_LAYOUT = "tile-hourly-unit-weights-v1"
_WEIGHTINGS = ("objective", "stores", "generators")


def _datarecord_build() -> str:
    """datarecord's installed git commit, or its version when it is not a git install.

    A git dependency reports a placeholder version, so only the commit tells one
    checkout from another.
    """
    direct_url = distribution("datarecord").read_text("direct_url.json")
    if direct_url:
        commit = json.loads(direct_url).get("vcs_info", {}).get("commit_id")
        if commit:
            return str(commit)[:12]
    return version("datarecord")


def scale_key(snapshots: int = SCALE_SNAPSHOTS, weight: int = 1) -> str:
    """The cache key: the seed's hash, pypsa and datarecord builds, the layout."""
    digest = pinned_sha256(SEED_KEY)[:16]
    pypsa_version = pypsa.__version__.replace("+", "-")
    key = f"{digest}-{pypsa_version}-datarecord{_datarecord_build()}-{_LAYOUT}"
    if (snapshots, weight) != (SCALE_SNAPSHOTS, 1):
        key += f"-{snapshots}x{weight}h"
    return key


def build_scale_network(
    snapshots: int = SCALE_SNAPSHOTS, weight: int = 1
) -> pypsa.Network:
    """The seed network tiled to `snapshots` snapshots of `weight` hours each."""
    network = pypsa.Network(str(remote_network(SEED_KEY)))
    steps = len(network.snapshots)
    index = pd.date_range(
        "2013-01-01", periods=snapshots, freq=f"{weight}h", name="snapshot"
    )
    pattern = np.arange(snapshots) % steps
    # Keep the 24-step frames and empty the originals, so `set_snapshots`
    # reindexes nothing and only one tiled copy is ever held.
    seeds = {}
    for c in network.components:
        for attr, frame in c.dynamic.items():
            if frame.shape[1]:
                seeds[c.name, attr] = frame
                c.dynamic[attr] = frame.iloc[:, :0]
    network.set_snapshots(index)
    for (component, attr), frame in seeds.items():
        network.components[component].dynamic[attr] = frame.iloc[pattern].set_axis(
            index
        )
    for column in _WEIGHTINGS:
        network.snapshot_weightings[column] = float(weight)
    return exportable(network)


def scale_record(
    cache_dir: Path, snapshots: int = SCALE_SNAPSHOTS, weight: int = 1
) -> Path:
    """The scale record under `cache_dir`, written on first use.

    `write_record_dir` renames its staging directory into place, so a
    `record` that exists is complete.
    """
    dest = cache_dir / scale_key(snapshots, weight) / "record"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_record_dir(build_scale_network(snapshots, weight), dest)
    return dest


def scale_record_fixture(
    request: pytest.FixtureRequest,
    snapshots: int = SCALE_SNAPSHOTS,
    weight: int = 1,
) -> Path:
    """The scale record in pytest's cache, shared by the scale gate and the benchmarks.

    Both share the `statistics-scale` cache directory, so the record is built once.
    """
    cache = request.config.cache
    assert cache is not None
    return scale_record(cache.mkdir("statistics-scale"), snapshots, weight)
