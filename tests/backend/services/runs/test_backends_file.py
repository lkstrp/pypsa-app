"""`load_backends_file` parsing and the `backends_file`/`backends_file_path`
settings that name the file it reads.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import (
    DEFAULT_REMOTE_ROOT,
    SlurmSshBackendSpec,
)
from pypsa_app.backend.settings import Settings

ENTRY: dict[str, Any] = {
    "name": "hpc-a",
    "type": "slurm-ssh",
    "host": "hpc.example.com",
    "user": "runner",
    "key_path": "/keys/hpc",
    "known_hosts": "/keys/known_hosts",
    "remote_root": "/scratch/runner",
}
MINIMAL: dict[str, Any] = {
    "name": "hpc-a",
    "type": "slurm-ssh",
    "host": "hpc.example.com",
}


def doc(*entries: dict[str, Any]) -> str:
    """A backends file body (JSON is YAML) holding `entries`."""
    return json.dumps({"backends": list(entries)})


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "backends.yaml"
    path.write_text(text)
    return path


# --- load_backends_file --------------------------------------------------


def test_missing_file_returns_empty_list(tmp_path: Path) -> None:
    assert load_backends_file(tmp_path / "does-not-exist.yaml") == []


def test_one_slurm_ssh_entry_parses_with_defaults_filled(tmp_path: Path) -> None:
    specs = load_backends_file(write(tmp_path, doc(ENTRY)))

    assert specs == [
        SlurmSshBackendSpec(
            name="hpc-a",
            type="slurm-ssh",
            host="hpc.example.com",
            user="runner",
            key_path="/keys/hpc",
            known_hosts="/keys/known_hosts",
            remote_root="/scratch/runner",
            pixi_cache_dir=None,
            profile="slurm",
            snakemake_args=[],
            default=False,
        )
    ]


def test_one_entry_may_be_marked_default(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        doc(
            {**MINIMAL, "name": "hpc-a", "host": "hpc-a.example.com"},
            {**MINIMAL, "name": "hpc-b", "host": "hpc-b.example.com", "default": True},
        ),
    )

    assert [spec.default for spec in load_backends_file(path)] == [False, True]


def test_alias_only_entry_leaves_ssh_to_its_own_config(tmp_path: Path) -> None:
    [spec] = load_backends_file(write(tmp_path, doc(MINIMAL)))

    assert spec.user is None
    assert spec.key_path is None
    assert spec.known_hosts is None
    assert spec.remote_root == DEFAULT_REMOTE_ROOT == "~/pypsa-app"
    assert spec.pixi_cache_dir is None


@pytest.mark.parametrize(
    ("body", "match"),
    [
        pytest.param(
            doc(
                {**MINIMAL, "default": True},
                {**MINIMAL, "name": "hpc-b", "default": True},
            ),
            "more than one entry marked default: hpc-a, hpc-b",
            id="two-defaults",
        ),
        pytest.param(
            doc({"name": "cluster-a", "type": "kubernetes"}),
            r"'cluster-a'\) has unknown type",
            id="unknown-type",
        ),
        pytest.param(
            doc({**ENTRY, "name": "cluster-a"}, {**ENTRY, "name": "cluster-a"}),
            "cluster-a",
            id="duplicate-name",
        ),
        pytest.param(doc({**ENTRY, "name": "local"}), "local", id="reserved-name"),
        pytest.param("- just\n- a\n- list\n", None, id="non-mapping-document"),
        pytest.param("other: 1\n", None, id="missing-backends-key"),
        pytest.param(
            doc({**MINIMAL, "host": "${DOES_NOT_EXIST_VAR}"}),
            "references unset environment variable DOES_NOT_EXIST_VAR",
            id="unset-env-in-host",
        ),
        pytest.param(
            doc({**MINIMAL, "pixi_cache_dir": "${DOES_NOT_EXIST_VAR}/pixi"}),
            "references unset environment variable DOES_NOT_EXIST_VAR",
            id="unset-env-in-pixi-cache-dir",
        ),
        pytest.param(
            doc({**ENTRY, "extra_field": "nope"}), "extra_field", id="unknown-field"
        ),
        *(
            pytest.param(doc({**ENTRY, field: "x"}), field, id=f"removed-field-{field}")
            for field in ("pull_exclude", "pixi_path", "partition", "account")
        ),
        *(
            pytest.param(
                doc({**MINIMAL, field: value}),
                f"{field} must be an absolute path or start with ~/",
                id=f"relative-{field}",
            )
            for field, value in (
                ("remote_root", "scratch/app"),
                ("pixi_cache_dir", "cache"),
            )
        ),
    ],
)
def test_an_invalid_file_raises(tmp_path: Path, body: str, match: str | None) -> None:
    with pytest.raises(UnavailableError, match=match):
        load_backends_file(write(tmp_path, body))


# --- SlurmSshBackendSpec env-reference and path expansion -------------------


def test_slurm_ssh_expands_env_references_in_every_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var, value in {
        "SSH_HOST": "hpc.example.com",
        "SSH_USER": "runner",
        "SSH_KEY": "/keys/hpc",
        "SSH_KNOWN_HOSTS": "/keys/known_hosts",
        "SSH_ROOT": "/scratch/runner",
        "SSH_PIXI": "/scratch/runner/.cache/pixi",
        "SSH_PROFILE": "cluster-profile",
        "SSH_ARG": "--cores=4",
    }.items():
        monkeypatch.setenv(var, value)

    path = write(
        tmp_path,
        doc(
            {
                "name": "hpc-a",
                "type": "slurm-ssh",
                "host": "${SSH_HOST}",
                "user": "${SSH_USER}",
                "key_path": "${SSH_KEY}",
                "known_hosts": "${SSH_KNOWN_HOSTS}",
                "remote_root": "${SSH_ROOT}",
                "pixi_cache_dir": "${SSH_PIXI}",
                "profile": "${SSH_PROFILE}",
                "snakemake_args": ["${SSH_ARG}", "--jobs=8"],
            }
        ),
    )

    (spec,) = load_backends_file(path)
    assert isinstance(spec, SlurmSshBackendSpec)
    assert spec.host == "hpc.example.com"
    assert spec.user == "runner"
    assert spec.key_path == "/keys/hpc"
    assert spec.known_hosts == "/keys/known_hosts"
    assert spec.remote_root == "/scratch/runner"
    assert spec.pixi_cache_dir == "/scratch/runner/.cache/pixi"
    assert spec.profile == "cluster-profile"
    assert spec.snakemake_args == ["--cores=4", "--jobs=8"]


def test_slurm_ssh_expands_a_leading_tilde_in_the_key_paths_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = write(
        tmp_path,
        doc(
            {
                **ENTRY,
                "key_path": "~/.ssh/id_ed25519",
                "known_hosts": "~/.ssh/known_hosts_hpc",
                "remote_root": "~/scratch/app",
                "pixi_cache_dir": "~/.cache/pixi",
            }
        ),
    )

    [spec] = load_backends_file(path)

    assert spec.key_path == f"{tmp_path}/home/.ssh/id_ed25519"
    assert spec.known_hosts == f"{tmp_path}/home/.ssh/known_hosts_hpc"
    assert spec.remote_root == "~/scratch/app"
    assert spec.pixi_cache_dir == "~/.cache/pixi"


@pytest.mark.parametrize(
    ("arg", "flag"),
    [
        ("--delete-all-output", "--delete-all-output"),
        ("${DENIED_ARG}", "--delete-all-output"),
        ("--touch", "--touch"),
        ("--cm", "--cleanup-metadata"),
    ],
)
def test_slurm_ssh_refuses_a_denied_snakemake_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arg: str, flag: str
) -> None:
    monkeypatch.setenv("DENIED_ARG", "--delete-all-output")
    path = write(tmp_path, doc({**ENTRY, "snakemake_args": [arg]}))

    with pytest.raises(UnavailableError, match=flag) as exc:
        load_backends_file(path)
    assert "hpc-a" in str(exc.value)


def test_slurm_ssh_keeps_reserved_snakemake_flags(tmp_path: Path) -> None:
    args = ["--workflow-profile", "profiles/hpc", "--executor", "slurm"]
    path = write(tmp_path, doc({**ENTRY, "snakemake_args": args}))

    [spec] = load_backends_file(path)
    assert spec.snakemake_args == args


def test_slurm_ssh_sweep_knobs_default_and_parse(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        doc(
            {**MINIMAL, "name": "a"},
            {**MINIMAL, "name": "b", "cache_cap_mib": 2048, "idle_days": 3},
        ),
    )

    a, b = load_backends_file(path)

    assert (a.cache_cap_mib, a.idle_days) == (None, 14)
    assert (b.cache_cap_mib, b.idle_days) == (2048, 3)


# --- settings --------------------------------------------------------------


def test_backends_file_setting_is_accepted_in_local_mode(tmp_path: Path) -> None:
    s = Settings(mode="local", runs={"backends_file": str(tmp_path / "backends.yaml")})
    assert s.runs.backends_file == str(tmp_path / "backends.yaml")


@pytest.mark.parametrize("explicit", [False, True])
def test_backends_file_path_defaults_under_data_dir_unless_explicit(
    tmp_path: Path, *, explicit: bool
) -> None:
    custom = tmp_path / "elsewhere" / "custom.yaml"
    runs = {"backends_file": str(custom)} if explicit else {}
    s = Settings(app={"data_dir": str(tmp_path)}, runs=runs)
    assert s.backends_file_path == (custom if explicit else tmp_path / "backends.yaml")
