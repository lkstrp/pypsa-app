"""Networks pinned by URL and sha256 in the app repo's `remote.toml`.

`fetch_network` downloads one into a cache directory on first use and returns its
path.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import tomllib
from pathlib import Path

import httpx

__all__ = ["PIN_FILE", "fetch_network", "load_pins"]

PIN_FILE = Path("tests/fixtures/networks/remote.toml")


def load_pins(app_repo: Path) -> dict[str, dict[str, str]]:
    """Return the pin table of `app_repo`, empty when the repo has no pin file."""
    pin_file = app_repo / PIN_FILE
    if not pin_file.is_file():
        return {}
    return tomllib.loads(pin_file.read_text(encoding="utf-8"))


def _download(url: str, dest: Path) -> None:
    with httpx.stream("GET", url, follow_redirects=True, timeout=300) as response:
        response.raise_for_status()
        with dest.open("wb") as out:
            for chunk in response.iter_bytes():
                out.write(chunk)


def _check(path: Path, pin: dict[str, str]) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != pin["sha256"]:
        msg = f"{pin['url']}: sha256 {digest.hexdigest()}, pinned {pin['sha256']}"
        raise ValueError(msg)


def fetch_network(key: str, pin: dict[str, str], cache_dir: Path) -> Path:
    """Return the cached `<key>-<sha256 prefix>.nc`.

    It is downloaded and hash-checked on first use.

    Renamed into place only once its sha256 matches, so no worker sees a partial file.
    """
    target = cache_dir / f"{key}-{pin['sha256'][:16]}.nc"
    if target.exists():
        return target
    cache_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=cache_dir, suffix=".part")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        _download(pin["url"], tmp)
        _check(tmp, pin)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target
