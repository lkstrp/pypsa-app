"""Every lock holds a safe certifi, and each uv lock is age gated and updated."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import tomllib
from typing import Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT

UV_LOCKS = subprocess.run(
    ["git", "ls-files", "uv.lock", "*/uv.lock"],
    cwd=REPO_ROOT,
    capture_output=True,
    text=True,
    check=True,
).stdout.split()
UV_DIRS = sorted("/" + lock.removesuffix("uv.lock").rstrip("/") for lock in UV_LOCKS)
PIXI_LOCK = "docker/guest/tools/pixi.lock"
# Older releases trust a root whose intermediate keys are compromised.
MIN_CERTIFI = (2026, 10, 19)
# They read `.h5` and `.xlsx`, and reading a stored HDF5 object runs its code.
READER_PACKAGES = ("tables", "openpyxl")


def _certifi_versions(lock: str) -> list[str]:
    text = (REPO_ROOT / lock).read_text(encoding="utf-8")
    if lock.endswith("uv.lock"):
        packages = tomllib.loads(text)["package"]
        return [p["version"] for p in packages if p["name"] == "certifi"]
    return re.findall(r"/certifi-([\d.]+)-", text)


@pytest.mark.parametrize("lock", [*UV_LOCKS, PIXI_LOCK])
def test_lock_holds_a_safe_certifi(lock: str) -> None:
    versions = _certifi_versions(lock)

    assert versions
    for version in versions:
        assert tuple(map(int, version.split("."))) >= MIN_CERTIFI


@pytest.mark.parametrize("package", READER_PACKAGES)
def test_network_reader_package_is_neither_locked_nor_installed(package: str) -> None:
    text = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")

    assert package not in {p["name"] for p in tomllib.loads(text)["package"]}
    assert importlib.util.find_spec(package) is None


def _dependabot_uv_entry() -> dict[str, Any]:
    config = yaml.safe_load(
        (REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    )
    [entry] = [u for u in config["updates"] if u["package-ecosystem"] == "uv"]
    return entry


def test_dependabot_updates_every_uv_lock() -> None:
    assert sorted(_dependabot_uv_entry().get("directories", [])) == UV_DIRS


def test_dependabot_still_opens_microsandbox_security_updates() -> None:
    """A `versions` ignore blocks security updates too, `update-types` does not."""
    ignores = _dependabot_uv_entry().get("ignore", [])
    [ignore] = [i for i in ignores if i["dependency-name"] == "microsandbox"]

    assert ignore == {
        "dependency-name": "microsandbox",
        "update-types": ["version-update:semver-minor", "version-update:semver-major"],
    }


@pytest.mark.parametrize("directory", UV_DIRS)
def test_uv_project_sets_its_own_age_gate(directory: str) -> None:
    pyproject = REPO_ROOT / directory.lstrip("/") / "pyproject.toml"
    uv = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"].get("uv", {})

    assert uv.get("exclude-newer") == "3 days"
