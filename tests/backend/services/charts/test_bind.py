"""The bind step: what a definition names, and the one version that keys its render."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import traceback
from datetime import UTC, datetime
from pathlib import PurePath
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.cache import DummyCacheService
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.charts.bind import (
    bind,
    bind_all,
    materialize,
    materialize_now,
)
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.store.digest import content_digest, file_stamp
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.record import record_version
from pypsa_app.backend.workdir.verified import FileChangedError
from tests.support.fifo import call_without_blocking
from tests.support.memo_cache import MemoCache, installed_memo_cache
from tests.support.networks import tiny
from tests.support.record_copies import add_record_copy
from tests.support.workdir import link_cached_output, put_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    with installed_memo_cache() as memo:
        yield memo


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _combined(*pairs: tuple[str, str]) -> str:
    return hashlib.sha256(json.dumps([list(p) for p in pairs]).encode()).hexdigest()


def _grid(*files_: str, window: str | None = None) -> Any:
    query: dict[str, Any] = {}
    if window is not None:
        query["window"] = {"file": window}
    return parse_definition({"source": "grid", "query": query, "files": list(files_)})


def _statistics(*networks: str) -> Any:
    return parse_definition(
        {
            "source": "statistics",
            "form": "stacked_bar",
            "query": {"metric": "capex"},
            "networks": list(networks),
        }
    )


def test_a_present_file_is_hashed_once(store_env, memo: MemoCache) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")

    bound = bind(db, project, _grid("a.csv"))

    assert bound.version == _combined(("a.csv", _sha(b"abc")))
    [key] = memo.store
    stat = local.stat()
    assert key == (
        f"filehash:{local}:{stat.st_size}:{stat.st_mtime_ns}"
        f":{stat.st_ino}:{stat.st_ctime_ns}"
    )
    memo.store[key] = "0" * 64  # a hit skips hashing
    assert bind(db, project, _grid("a.csv")).version == _combined(("a.csv", "0" * 64))


def test_a_project_file_named_like_a_digest_is_hashed(store_env) -> None:
    db, _user, project = store_env
    name = "0" * 64
    put_file(project, name, b"abc")

    assert bind(db, project, _grid(name)).version == _combined((name, _sha(b"abc")))


def test_a_store_linked_file_is_keyed_by_its_digest_name_without_reading(
    store_env, tmp_path: Path, memo: MemoCache
) -> None:
    db, _user, project = store_env
    source = tmp_path / "src.bin"
    source.write_bytes(b"x")
    store = content_store()
    digest = store.put(source)
    link_cached_output(project, "a.nc", store.local_path(digest))

    assert bind(db, project, _grid("a.nc")).version == _combined(("a.nc", digest))
    assert memo.store == {}  # a hash read of the bytes would have been memoised


def test_a_missing_file_is_keyed_by_its_state_and_a_live_run_by_its_own(
    store_env,
) -> None:
    from tests.support.door import add_pypsa_eur_run

    db, _user, project = store_env

    missing = bind(db, project, _grid("gone.nc"))
    add_pypsa_eur_run(db, project)
    live = bind(db, project, _grid("gone.nc"))

    assert missing.version == _combined(("gone.nc", "missing"))
    assert live.version == _combined(("gone.nc", "live"))


def test_changed_bytes_give_a_new_version(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"one")
    before = bind(db, project, _grid("a.csv")).version
    put_file(project, "a.csv", b"two!")

    assert bind(db, project, _grid("a.csv")).version != before


def test_the_window_file_joins_the_paths_once(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.nc", b"a")
    put_file(project, "eu.geojson", b"b")

    framed = bind(db, project, _grid("a.nc", window="./eu.geojson"))
    same = bind(db, project, _grid("a.nc", window="./a.nc"))

    assert framed.paths == ("a.nc", "eu.geojson")
    assert same.paths == ("a.nc",)


def test_two_geometry_files_bind_in_order(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "inputs/regions.geojson", b"a")
    put_file(project, "inputs/costs.csv", b"b")
    join = {"file": "./inputs/costs.csv", "on": "n", "value": "v"}
    definition = parse_definition(
        {
            "source": "geometry",
            "query": {"join": join},
            "files": ["inputs/regions.geojson", "./inputs/costs.csv"],
        }
    )

    assert bind(db, project, definition).paths == (
        "inputs/regions.geojson",
        "inputs/costs.csv",
    )


@pytest.mark.xdist_group("tiny_record")
def test_a_record_is_keyed_by_its_record_version(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_copy(project, "networks/a.record", tiny)

    bound = bind(db, project, _statistics(rel))

    version = record_version(project_dir(project) / rel)
    assert bound.binds == "records"
    assert bound.paths == (rel,)
    assert bound.version == _combined((rel, version))
    assert bound.locals == {}


def test_a_missing_network_is_a_404(store_env) -> None:
    db, _user, project = store_env
    with pytest.raises(NotFoundError, match=r"Network nope\.record not found"):
        bind(db, project, _statistics("nope.record"))


@pytest.mark.xdist_group("tiny_record")
def test_a_network_named_twice_is_a_422(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_copy(project, "networks/a.record", tiny)
    with pytest.raises(UnprocessableError, match="duplicate network"):
        bind(db, project, _statistics(rel, f"./{rel}"))


@pytest.mark.xdist_group("tiny_record")
def test_bind_all_matches_bind(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    put_file(project, "b.csv", b"de")
    rel = add_record_copy(project, "networks/a.record", tiny)
    definitions = [
        _grid("a.csv"),
        _grid("b.csv"),
        _grid("gone.nc"),
        _statistics(rel),
        _statistics("nope.record"),
    ]
    one_by_one = [bind(db, project, d) for d in definitions[:4]]

    batched = bind_all(db, project, definitions)

    assert batched == [*one_by_one, None]


def test_materialize_hands_present_files_by_path(store_env) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")
    bound = bind(db, project, _grid("a.csv"))

    done = asyncio.run(materialize(db, project, bound))

    assert done.locals == {"a.csv": local}
    assert done.version == bound.version


def test_materialize_keys_a_file_replaced_after_bind_by_its_new_bytes(
    store_env,
) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"one")
    bound = bind(db, project, _grid("a.csv"))
    put_file(project, "a.csv", b"two!")

    done = asyncio.run(materialize(db, project, bound))

    assert done.version == _combined(("a.csv", _sha(b"two!")))


def test_materialize_reads_an_unchanged_file_once_without_a_memo(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    hashed: list[str] = []

    class CountHashes(DummyCacheService):
        """A memo that keeps nothing, and is written once per file hashed."""

        def set(self, key: str, value: Any, ttl: int) -> bool:
            hashed.append(key)
            return super().set(key, value, ttl)

    cache_module.service.install(CountHashes())
    try:
        bound = bind(db, project, _grid("a.csv"))
        done = asyncio.run(materialize(db, project, bound))
    finally:
        cache_module.service.reset()

    assert done.version == _combined(("a.csv", _sha(b"abc")))
    assert len(hashed) == 1


def _swap_as_it_is_opened(
    monkeypatch: pytest.MonkeyPatch, file: Path, outside: Path
) -> None:
    """Link `file` to `outside` as `open_verified` opens it, past every check."""
    real = os.open

    def swap_then_open(path: Any, *args: Any, **kwargs: Any) -> int:
        verifying = any(f.name == "open_verified" for f in traceback.extract_stack())
        if verifying and PurePath(path).name == file.name and not file.is_symlink():
            file.unlink()
            file.symlink_to(outside)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_then_open)


@pytest.mark.parametrize("step", ["bind", "materialize"])
def test_a_file_swapped_for_a_link_before_it_is_opened_is_a_422(
    store_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"abc")
    outside = tmp_path / "outside.csv"
    outside.write_bytes(b"abc")
    bound = bind(db, project, _grid("a.csv"))
    _swap_as_it_is_opened(monkeypatch, local, outside)

    def run() -> None:
        if step == "bind":
            bind(db, project, _grid("a.csv"))
        else:
            asyncio.run(materialize(db, project, bound))

    with pytest.raises(UnprocessableError, match=r"a\.csv could not be read") as exc:
        run()
    assert str(tmp_path) not in str(exc.value)


@pytest.mark.parametrize("read", [content_digest, file_stamp])
def test_a_fifo_is_refused_without_blocking(
    tmp_path: Path, read: Callable[[Path], object]
) -> None:
    fifo = tmp_path.resolve() / "a.csv"
    os.mkfifo(fifo)

    with pytest.raises(FileChangedError):
        call_without_blocking(fifo, lambda: read(fifo))


def test_materialize_now_refuses_a_file_bound_definition(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"abc")
    bound = bind(db, project, _grid("a.csv"))

    with pytest.raises(UnprocessableError, match="file-bound"):
        materialize_now(project, bound)


@pytest.mark.xdist_group("tiny_record")
def test_materialize_on_records_resolves_the_record_dirs(store_env) -> None:
    db, _user, project = store_env
    rel = add_record_copy(project, "networks/a.record", tiny)
    bound = bind(db, project, _statistics(rel))

    done = asyncio.run(materialize(db, project, bound))

    assert done.locals == {rel: project_dir(project) / rel}
    assert done.version == bound.version


def test_a_write_landing_after_the_hash_re_keys_on_materialize(store_env) -> None:
    db, _user, project = store_env
    put_file(project, "a.csv", b"one")

    class WriteAfterHash(MemoCache):
        """Rewrites the file when bind memoizes its first hash."""

        def set(self, key: str, value: Any, ttl: int) -> bool:
            if not self.store:
                put_file(project, "a.csv", b"two!")
            return super().set(key, value, ttl)

    cache_module.service.install(WriteAfterHash())
    try:
        bound = bind(db, project, _grid("a.csv"))
        done = asyncio.run(materialize(db, project, bound))
    finally:
        cache_module.service.reset()

    assert done.version == _combined(("a.csv", _sha(b"two!")))


def test_a_replacement_keeping_size_and_mtime_re_keys_on_materialize(
    store_env,
) -> None:
    db, _user, project = store_env
    local = put_file(project, "a.csv", b"one")
    mtime_ns = local.stat().st_mtime_ns
    bound = bind(db, project, _grid("a.csv"))
    local.unlink()
    put_file(project, "a.csv", b"two")
    os.utime(local, ns=(mtime_ns, mtime_ns))

    done = asyncio.run(materialize(db, project, bound))

    assert done.version == _combined(("a.csv", _sha(b"two")))
