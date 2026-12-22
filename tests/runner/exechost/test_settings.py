"""`ExecHostSettings` required fields and the derived `RunnerConfig`."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from runner._vm import VmSettings
from runner.exechost._settings import ExecHostSettings
from runner.pixi import PixiLayout

SECRET = "s3cret-s3cret-s3cret"


@pytest.mark.parametrize("secret", [None, "short"])
def test_a_missing_or_short_secret_is_refused(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    monkeypatch.delenv("EXEC_HOST_SECRET", raising=False)
    given = {} if secret is None else {"secret": secret}

    with pytest.raises(ValidationError):
        ExecHostSettings(projects_root="/work", EXEC_RUNTIME="unsafe-process", **given)


def test_relative_projects_root_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        ExecHostSettings(
            secret=SECRET, projects_root="work", EXEC_RUNTIME="unsafe-process"
        )


def test_runtime_reads_exec_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXEC_RUNTIME", "unsafe-process")
    monkeypatch.setenv("EXEC_HOST_SECRET", SECRET)
    monkeypatch.setenv("EXEC_HOST_PROJECTS_ROOT", "/work")

    assert ExecHostSettings().runtime == "unsafe-process"


def test_runtime_defaults_to_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EXEC_RUNTIME", raising=False)

    assert ExecHostSettings(secret=SECRET, projects_root="/work").runtime == "disabled"


def test_runtime_refuses_unknown_values() -> None:
    with pytest.raises(ValidationError, match="EXEC_RUNTIME"):
        ExecHostSettings(
            secret=SECRET,
            projects_root="/work",
            EXEC_RUNTIME="exec-host",
        )


def test_runner_config_roots_the_site_tier_in_the_store() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(store_dir="/store"))

    assert config.site_tier == "/store/tier"
    assert config.local_runtime == "unsafe-process"
    assert not hasattr(config, "vm")
    assert not hasattr(config, "max_vms")
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_runner_config_carries_the_vm_install_timeout() -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    config = settings.runner_config(VmSettings(install_timeout=900))

    assert config.install_timeout == 900


@pytest.mark.parametrize(
    ("vm_kwargs", "root"),
    [({}, "/work/.pixi"), ({"pixi_dir": "/pixi"}, "/pixi")],
    ids=["beneath-the-projects-root", "the-vm-layout-wins"],
)
def test_runner_config_pixi_layout(vm_kwargs: dict[str, str], root: str) -> None:
    settings = ExecHostSettings(
        secret=SECRET, projects_root="/work", EXEC_RUNTIME="unsafe-process"
    )

    assert settings.runner_config(VmSettings(**vm_kwargs)).pixi == PixiLayout.from_root(
        root
    )
