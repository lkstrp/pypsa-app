"""Locks hold a safe certifi, uv locks are age gated, Dependabot covers every folder."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import tomllib
from typing import Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT


def _tracked(name: str) -> list[str]:
    return subprocess.run(
        ["git", "ls-files", name, f"*/{name}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()


def _folder(path: str) -> str:
    return "/" + path.rpartition("/")[0]


UV_LOCKS = _tracked("uv.lock")
UV_DIRS = sorted(map(_folder, UV_LOCKS))
# The type generator's lock is pinned by hand because it needs TypeScript 5.
CODEGEN_DIR = "/frontend/app/codegen"
PIXI_LOCK = "docker/guest/tools/pixi.lock"
PIXI_MANIFEST = "docker/guest/tools/pixi.toml"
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


@pytest.mark.parametrize("package", ["pypsa", "datarecord"])
def test_sandbox_has_the_version_of_the_app(package: str) -> None:
    def read(name: str) -> str:
        return (REPO_ROOT / name).read_text(encoding="utf-8")

    dependencies = tomllib.loads(read("pyproject.toml"))["project"]["dependencies"]
    [pin] = [
        d.removeprefix(f"{package}==")
        for d in dependencies
        if d.startswith(f"{package}==")
    ]
    app_lock = [
        p["version"]
        for p in tomllib.loads(read("uv.lock"))["package"]
        if p["name"] == package
    ]
    sandbox = tomllib.loads(read(PIXI_MANIFEST))["pypi-dependencies"][package]
    sandbox_lock = re.findall(
        rf"^  name: {package}\n  version: (\S+)$", read(PIXI_LOCK), re.MULTILINE
    )

    assert app_lock == [pin]
    assert sandbox["version"] == f"=={pin}"
    assert set(sandbox_lock) == {pin}


def _dependabot_entry(ecosystem: str) -> dict[str, Any]:
    config = yaml.safe_load(
        (REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    )
    [entry] = [u for u in config["updates"] if u["package-ecosystem"] == ecosystem]
    return entry


@pytest.mark.parametrize(
    ("ecosystem", "filename"),
    [
        pytest.param("uv", "uv.lock", id="uv"),
        pytest.param("npm", "package-lock.json", id="npm"),
        pytest.param("docker", "Dockerfile", id="docker"),
    ],
)
def test_dependabot_updates_every_folder(ecosystem: str, filename: str) -> None:
    folders = {_folder(f) for f in _tracked(filename) if not f.startswith("tests/")}

    assert sorted(_dependabot_entry(ecosystem).get("directories", [])) == sorted(
        folders - {CODEGEN_DIR}
    )


def test_dependabot_follows_the_sandbox_sdk() -> None:
    ignored = [i["dependency-name"] for i in _dependabot_entry("uv").get("ignore", [])]

    assert "microsandbox" not in ignored


@pytest.mark.parametrize("directory", UV_DIRS)
def test_uv_project_sets_its_own_age_gate(directory: str) -> None:
    pyproject = REPO_ROOT / directory.lstrip("/") / "pyproject.toml"
    uv = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"].get("uv", {})

    assert uv.get("exclude-newer") == "3 days"
