from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from runner._errors import EnvInstallError
from runner.pixi import (
    LOCK_FILES,
    PIXI_RELEASE_BASE,
    PIXI_VERSION,
    lock_hash,
    read_env,
)

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


def _dockerfile() -> str:
    if not DOCKERFILE.exists():
        pytest.skip("no repository Dockerfile (installed wheel)")
    return re.sub(r"\\\n\s*", " ", DOCKERFILE.read_text())


def test_pin_matches_the_dockerfile():
    pins = re.findall(
        r"^FROM ghcr\.io/prefix-dev/pixi:([^@\s]+)@sha256:[0-9a-f]{64} AS pixi$",
        _dockerfile(),
        flags=re.MULTILINE,
    )
    assert pins == [PIXI_VERSION]


def test_the_dockerfile_fetches_no_unverified_script():
    text = _dockerfile()
    assert re.findall(r"^ADD\s+(?:--\S+\s+)*https?://.*", text, re.MULTILINE) == []
    assert re.findall(r"\b(?:curl|wget)\b[^\n]*\|\s*(?:ba|da|z)?sh\b.*", text) == []


def test_release_base_is_the_github_asset_host():
    assert PIXI_RELEASE_BASE == "https://github.com/prefix-dev/pixi/releases/download"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_lock_hash_is_none_without_a_lockfile(tmp_path: Path):
    (tmp_path / "pixi.toml").write_text("x")
    assert lock_hash(tmp_path) is None


def test_lock_hash_skips_missing_manifests(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    listing = f"{_digest('lock')}  pixi.lock\n"
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_orders_by_lock_files(tmp_path: Path):
    for name in LOCK_FILES:
        (tmp_path / name).write_text(f"# {name}\n")
    listing = "".join(f"{_digest(f'# {n}\n')}  {n}\n" for n in LOCK_FILES)
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_changes_with_a_manifest_edit(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    before = lock_hash(tmp_path)
    (tmp_path / "pixi.toml").write_text("[project]\n")
    assert lock_hash(tmp_path) != before


def _vendored(workdir: Path, path: str = "vendor/x") -> Path:
    (workdir / "pixi.lock").write_text("lock")
    (workdir / "pixi.toml").write_text(
        f'[workspace]\nname = "w"\n\n[pypi-dependencies]\nx = {{ path = "{path}" }}\n'
    )
    return workdir / "vendor" / "x"


def test_read_env_lists_the_files_of_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    (plugin / "src" / "__pycache__").mkdir(parents=True)
    (plugin / "src" / "__pycache__" / "m.pyc").write_bytes(b"pyc")
    (plugin / ".git").mkdir()
    (plugin / ".git" / "HEAD").write_text("ref")
    (plugin / "src" / "m.py").write_text("x = 1\n")
    (plugin / "pyproject.toml").write_text("[project]\nname = 'x'\n")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pixi.toml",
        "vendor/x/pyproject.toml",
        "vendor/x/src/m.py",
    ]


def test_read_env_reads_features_targets_and_pyproject(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pixi.feature.f.target.linux-64.dependencies]\n"
        'a = { path = "a" }\n'
        "[tool.pixi.target.osx-arm64.pypi-dependencies]\n"
        'b = { path = "b.whl" }\n'
    )
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_text("a")
    (tmp_path / "b.whl").write_bytes(b"wheel")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pyproject.toml",
        "a/f",
        "b.whl",
    ]


def test_lock_hash_changes_with_a_vendored_file(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    (plugin / "m.py").write_text("x = 1\n")
    before = lock_hash(tmp_path)
    (plugin / "m.py").write_text("x = 2\n")
    assert lock_hash(tmp_path) != before


@pytest.mark.parametrize("path", ["/etc", "../outside", "vendor/../../outside"])
def test_read_env_refuses_a_path_outside_the_workdir(tmp_path: Path, path: str):
    workdir = tmp_path / "w"
    workdir.mkdir()
    (tmp_path / "outside").mkdir()
    _vendored(workdir, path)

    with pytest.raises(EnvInstallError, match="refusing"):
        read_env(workdir)


def test_read_env_refuses_a_symlink_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("key")
    (plugin / "leak").symlink_to(secret)

    with pytest.raises(EnvInstallError, match=r"vendor/x/leak.*symlink"):
        read_env(tmp_path)


def test_read_env_refuses_a_symlinked_directory_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    (plugin / "m.py").write_text("x = 1\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("key")
    (plugin / "lib").symlink_to(elsewhere)

    with pytest.raises(
        EnvInstallError,
        match=r"vendor/x/lib in the workflow is a symlink; refusing to install from it",
    ):
        read_env(tmp_path)


@pytest.mark.parametrize("name", [".venv", ".pixi", "__pycache__"])
def test_read_env_ignores_a_symlinked_skipped_directory(tmp_path: Path, name: str):
    plugin = _vendored(tmp_path)
    (plugin / "src").mkdir(parents=True)
    (plugin / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    (plugin / "src" / "m.py").write_text("x = 1\n")
    baseline = read_env(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "f").write_text("outside")
    (plugin / name).symlink_to(elsewhere)
    (plugin / "src" / name).symlink_to(elsewhere)

    snapshot = read_env(tmp_path)

    assert [f.name for f in snapshot.files] == [f.name for f in baseline.files]
    assert snapshot.digest == baseline.digest


def test_read_env_ships_nothing_more_for_the_workdir_itself(tmp_path: Path):
    _vendored(tmp_path, ".")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "out.nc").write_bytes(b"nc")

    assert [f.name for f in read_env(tmp_path).files] == ["pixi.lock", "pixi.toml"]


def test_read_env_refuses_a_symlink_inside_the_dependency_path(tmp_path: Path):
    _vendored(tmp_path, "link/x")
    (tmp_path / "vendor" / "x").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "vendor")

    with pytest.raises(EnvInstallError, match="symlink"):
        read_env(tmp_path)


def test_read_env_refuses_a_fifo_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    os.mkfifo(plugin / "pipe")

    with pytest.raises(EnvInstallError, match="not a regular file"):
        read_env(tmp_path)


def test_read_env_refuses_a_symlink_loop_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    (plugin / "loop").symlink_to("loop")

    with pytest.raises(EnvInstallError, match=r"vendor/x/loop.*symlink"):
        read_env(tmp_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_read_env_raises_on_an_unsearchable_dependency_directory(tmp_path: Path):
    locked = _vendored(tmp_path) / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("f")
    locked.chmod(0o444)

    try:
        with pytest.raises(PermissionError):
            read_env(tmp_path)
    finally:
        locked.chmod(0o755)


def test_lock_hash_refuses_an_unparsable_manifest(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text("[workspace\n")

    with pytest.raises(EnvInstallError, match=r"pixi\.toml.*TOML"):
        lock_hash(tmp_path)


def test_digest_matches_the_listing_formula(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock\xff")
    (tmp_path / "pixi.toml").write_text(
        '[pypi-dependencies]\nx = { path = "vendor/x.whl" }\n'
    )
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "x.whl").write_bytes(b"wheel")

    names = ["pixi.lock", "pixi.toml", "vendor/x.whl"]
    listing = "".join(
        f"{hashlib.sha256((tmp_path / n).read_bytes()).hexdigest()}  {n}\n"
        for n in names
    )

    assert lock_hash(tmp_path) == hashlib.sha256(listing.encode()).hexdigest()


def test_manifest_is_pyproject_without_a_pixi_toml(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pyproject.toml").write_text("[tool.pixi]\n")

    snap = read_env(tmp_path)

    assert snap is not None
    assert snap.manifest == "pyproject.toml"


def test_manifest_is_pixi_toml_when_present(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text("")
    (tmp_path / "pyproject.toml").write_text("")

    snap = read_env(tmp_path)

    assert snap is not None
    assert snap.manifest == "pixi.toml"


def _listing_digest(workdir: Path, names: list[str]) -> str:
    listing = "".join(
        f"{hashlib.sha256((workdir / n).read_bytes()).hexdigest()}  {n}\n"
        for n in names
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def test_read_env_without_a_package_table_keeps_its_files_and_digest(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text(
        '[workspace]\nname = "w"\n'
        '[dependencies]\nr = { path = "r" }\n'
        '[pypi-dependencies]\np = { path = "p.whl" }\n'
        '[feature.f.dependencies]\nf = { path = "f" }\n'
        '[target.linux-64.pypi-dependencies]\nt = { path = "t" }\n'
    )
    for name in ("r", "f", "t"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.txt").write_text(name)
    (tmp_path / "p.whl").write_bytes(b"wheel")

    names = ["pixi.lock", "pixi.toml", "f/x.txt", "p.whl", "r/x.txt", "t/x.txt"]
    assert [f.name for f in read_env(tmp_path).files] == names
    assert lock_hash(tmp_path) == _listing_digest(tmp_path, names)


def _package_dep(workdir: Path, table: str, path: str = "pkgdep") -> None:
    (workdir / "pixi.lock").write_text("lock")
    (workdir / "pixi.toml").write_text(
        f'[workspace]\nname = "w"\n[{table}]\npkgdep = {{ path = "{path}" }}\n'
    )
    (workdir / "pkgdep").mkdir()
    (workdir / "pkgdep" / "c.txt").write_text("c")


@pytest.mark.parametrize(
    "key", ["host-dependencies", "build-dependencies", "run-dependencies"]
)
def test_read_env_lists_a_package_path_dependency(tmp_path: Path, key: str):
    _package_dep(tmp_path, f"package.{key}")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pixi.toml",
        "pkgdep/c.txt",
    ]


def test_read_env_lists_a_package_target_path_dependency(tmp_path: Path):
    _package_dep(tmp_path, "package.target.linux-64.host-dependencies")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pixi.toml",
        "pkgdep/c.txt",
    ]


def test_read_env_lists_a_pyproject_package_path_dependency(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pixi.package.run-dependencies]\npkgdep = { path = "pkgdep" }\n'
    )
    (tmp_path / "pkgdep").mkdir()
    (tmp_path / "pkgdep" / "c.txt").write_text("c")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pyproject.toml",
        "pkgdep/c.txt",
    ]


def test_lock_hash_changes_with_a_package_dependency_edit(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text(
        '[dependencies]\ndep = { path = "dep" }\n'
        '[package.host-dependencies]\npkgdep = { path = "pkgdep" }\n'
    )
    for name, file in (("dep", "d.txt"), ("pkgdep", "c.txt")):
        (tmp_path / name).mkdir()
        (tmp_path / name / file).write_text(name)

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pixi.toml",
        "dep/d.txt",
        "pkgdep/c.txt",
    ]
    before = lock_hash(tmp_path)
    (tmp_path / "pkgdep" / "c.txt").write_text("edited")
    assert lock_hash(tmp_path) != before


@pytest.mark.parametrize("path", ["/etc", "../outside"])
def test_read_env_refuses_a_package_path_outside_the_workdir(tmp_path: Path, path: str):
    workdir = tmp_path / "w"
    workdir.mkdir()
    (tmp_path / "outside").mkdir()
    _package_dep(workdir, "package.host-dependencies", path)

    with pytest.raises(EnvInstallError, match="refusing"):
        read_env(workdir)


def _locked(workdir: Path, manifest: str = "") -> None:
    (workdir / "pixi.lock").write_text("lock")
    (workdir / "pixi.toml").write_text(manifest)


def _sparse(path: Path, size: int) -> None:
    with path.open("wb") as fh:
        fh.truncate(size)


def test_read_env_refuses_an_oversized_lock(tmp_path: Path):
    _sparse(tmp_path / "pixi.lock", 64 * 1024 * 1024 + 1)

    with pytest.raises(EnvInstallError, match=r"pixi\.lock.*67108864 bytes"):
        read_env(tmp_path)


@pytest.mark.parametrize("name", ["pixi.toml", "pyproject.toml"])
def test_read_env_caps_a_manifest(tmp_path: Path, name: str):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / name).write_bytes(b"#" * (1024 * 1024))
    assert read_env(tmp_path) is not None

    (tmp_path / name).write_bytes(b"#" * (1024 * 1024 + 1))

    with pytest.raises(EnvInstallError, match=rf"{name}.*1048576 bytes"):
        read_env(tmp_path)


def test_read_env_caps_the_bytes_of_all_files_together(tmp_path: Path):
    _locked(tmp_path, '[dependencies]\nd = { path = "d" }\n')
    (tmp_path / "d").mkdir()
    head = sum((tmp_path / n).stat().st_size for n in ("pixi.lock", "pixi.toml"))
    left = 64 * 1024 * 1024 - head
    _sparse(tmp_path / "d" / "a", left)
    assert read_env(tmp_path) is not None

    _sparse(tmp_path / "d" / "a", left + 1)

    with pytest.raises(EnvInstallError, match=r"d/a.*67108864 bytes"):
        read_env(tmp_path)


def _empty_files(directory: Path, count: int) -> None:
    directory.mkdir()
    for i in range(count):
        (directory / str(i)).touch()


@pytest.mark.parametrize(
    "dep",
    [
        pytest.param("d", id="directory"),
        pytest.param("d/b", id="single-file"),
    ],
)
def test_read_env_caps_the_number_of_files(tmp_path: Path, dep: str):
    _locked(
        tmp_path,
        '[dependencies]\nbulk = { path = "bulk" }\n'
        f'a = {{ path = "d/a" }}\nd = {{ path = "{dep}" }}\n',
    )
    (tmp_path / "d").mkdir()
    for name in ("a", "b"):
        (tmp_path / "d" / name).write_text(name)
    # The lock, the manifest, `d/a` and `d/b` make up the rest.
    _empty_files(tmp_path / "bulk", 10_000 - 4)
    assert len(read_env(tmp_path).files) == 10_000

    (tmp_path / "bulk" / "one-more").touch()

    with pytest.raises(EnvInstallError, match="more than 10000 files"):
        read_env(tmp_path)


def test_read_env_caps_the_number_of_directories(tmp_path: Path):
    _locked(tmp_path, '[dependencies]\nd = { path = "d" }\n')
    (tmp_path / "d").mkdir()
    for i in range(10_000):
        (tmp_path / "d" / str(i)).mkdir()

    with pytest.raises(EnvInstallError, match="more than 10000 directories"):
        read_env(tmp_path)


@pytest.mark.parametrize(
    "manifest",
    [
        pytest.param("a = " + "[" * 100_000 + "]" * 100_000, id="nesting"),
        pytest.param("a = " + "1" * 10_000, id="huge-integer"),
    ],
)
def test_read_env_refuses_a_manifest_the_parser_gives_up_on(
    tmp_path: Path, manifest: str
):
    _locked(tmp_path, manifest)

    with pytest.raises(EnvInstallError, match=r"pixi\.toml.*TOML"):
        read_env(tmp_path)


@pytest.mark.parametrize(
    "line",
    ["[{}]", "{} = 1", "x = {{ {} = 1 }}"],
    ids=["header", "key", "inline-table"],
)
@pytest.mark.parametrize("dot", [".", " .\t"], ids=["plain", "spaced"])
@pytest.mark.parametrize("part", ["a", "'a.b'", '"a\\"b"'])
def test_read_env_refuses_a_key_of_too_many_parts(
    tmp_path: Path, line: str, dot: str, part: str
):
    _locked(tmp_path, line.format(dot.join([part] * 16)))
    assert read_env(tmp_path) is not None

    _locked(tmp_path, line.format(dot.join([part] * 17)))
    with pytest.raises(EnvInstallError, match="parts"):
        read_env(tmp_path)


def test_read_env_refuses_a_nul_byte_in_a_dependency_path(tmp_path: Path):
    _locked(tmp_path, '[dependencies]\nd = { path = "a\\u0000b" }\n')

    with pytest.raises(EnvInstallError, match="NUL"):
        read_env(tmp_path)
