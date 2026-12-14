"""Networks pinned by URL and sha256 in `tests/fixtures/networks/remote.toml`.

`remote_network` downloads one into pypsa's cache on first use and returns its path.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import tomllib
from pathlib import Path
from urllib.request import urlretrieve

import pypsa

__all__ = ["PIN_FILE", "pinned_sha256", "remote_network"]

PIN_FILE = Path(__file__).resolve().parents[1] / "fixtures" / "networks" / "remote.toml"


def _cache_dir() -> Path:
    return pypsa.examples._cache_root() / "pypsa-app"


def _pin(key: str) -> dict[str, str]:
    return tomllib.loads(PIN_FILE.read_text())[key]


def pinned_sha256(key: str) -> str:
    """The sha256 the pin file holds for `key`."""
    return _pin(key)["sha256"]


def remote_network(key: str) -> Path:
    """The cached `<key>-<sha256 prefix>.nc`, downloaded and hash-checked on first use.

    Renamed into place only once its sha256 matches, so no worker sees a partial file.
    """
    pin = _pin(key)
    target = _cache_dir() / f"{key}-{pin['sha256'][:16]}.nc"
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".part")
    os.close(fd)
    try:
        urlretrieve(pin["url"], tmp)
        actual = hashlib.sha256(Path(tmp).read_bytes()).hexdigest()
        if actual != pin["sha256"]:
            msg = f"{pin['url']}: sha256 {actual}, pinned {pin['sha256']}"
            raise ValueError(msg)
        Path(tmp).replace(target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target
