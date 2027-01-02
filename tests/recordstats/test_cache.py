"""The process cache behind `open_record`: hits, stamps, eviction, concurrency."""

from __future__ import annotations

import os
import shutil
import threading
from typing import TYPE_CHECKING, Any

import pytest

from recordstats import cache as cache_module
from recordstats import set_record_link_roots
from recordstats.cache import RecordCache
from recordstats.errors import CorruptRecordError, RecordReadError
from recordstats.query import StatisticsQuery
from tests.recordstats.networks import (
    dispatch_network,
    renew_manifest,
    write_record_dir,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# The records are written once, in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-cache")

QUERY = StatisticsQuery(metric="supply", networks=["n"])


@pytest.fixture(scope="module")
def paths(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    root = tmp_path_factory.mktemp("cache")
    out = [root / name for name in ("a", "b", "c")]
    write_record_dir(dispatch_network(), out[0])
    for path in out[1:]:
        shutil.copytree(out[0], path)
    return out


@pytest.fixture
def cache() -> Iterator[RecordCache]:
    cache = RecordCache(capacity=8)
    yield cache
    cache.clear()


def test_second_open_is_a_hit_that_sees_the_first_views(
    cache: RecordCache, paths: list[Path]
) -> None:
    with cache.open(paths[0]) as first:
        view = first.static_view("Generator")
        assert cache.misses == 1
        with cache.open(paths[0]) as second:
            assert cache.misses == 1
            count = second.query(f'SELECT count(*) AS n FROM "{view}"')
            assert int(count["n"].iloc[0]) > 0


def test_a_failing_open_is_not_counted_as_a_miss(
    cache: RecordCache, tmp_path: Path
) -> None:
    (tmp_path / "manifest.json").write_text("not json")

    with pytest.raises(CorruptRecordError):
        cache.open(tmp_path)

    assert cache.misses == 0


def test_rewritten_manifest_is_a_miss(cache: RecordCache, paths: list[Path]) -> None:
    path = paths[1]
    with cache.open(path):
        pass
    manifest = path / "manifest.json"
    stat = manifest.stat()
    renew_manifest(path)
    os.utime(manifest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    before = cache.misses
    with cache.open(path):
        pass
    assert cache.misses == before + 1


def test_a_relinked_manifest_is_a_miss(cache: RecordCache, tmp_path: Path) -> None:
    path, store = tmp_path / "net", tmp_path / "store"
    write_record_dir(dispatch_network(), path)
    store.mkdir()
    manifest = path / "manifest.json"
    shutil.copy(manifest, store / "one")
    renew_manifest(path)
    shutil.copy(manifest, store / "two")
    set_record_link_roots(lambda: store)
    try:
        for blob in ("one", "two"):
            manifest.unlink()
            manifest.symlink_to(store / blob)
            os.utime(manifest, (1_000_000, 1_000_000), follow_symlinks=False)
            with cache.open(path):
                pass
    finally:
        set_record_link_roots()
    assert cache.misses == 2


def test_a_record_rewritten_during_its_open_is_served_but_not_kept(
    cache: RecordCache, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "net"
    write_record_dir(dispatch_network(), path)
    original = (path / "manifest.json").read_bytes()
    real = shutil.copyfileobj

    def rewriting(*args: Any) -> None:
        real(*args)
        renew_manifest(path)

    monkeypatch.setattr(shutil, "copyfileobj", rewriting)
    held = cache.open(path)
    con = held.views.con
    con.execute("SELECT 1")
    held.close()
    with pytest.raises(Exception, match=r"(?i)closed|connection"):
        con.execute("SELECT 1")
    monkeypatch.undo()

    (path / "manifest.json").write_bytes(original)
    with cache.open(path):
        pass
    assert cache.misses == 2


def test_a_hit_does_not_follow_a_link_swapped_in(
    cache: RecordCache, tmp_path: Path
) -> None:
    path = tmp_path / "net"
    write_record_dir(dispatch_network(), path)
    with cache.open(path):
        pass
    data = path / "attributes" / "p_nom.parquet"
    data.unlink()
    data.symlink_to(tmp_path / "outside.parquet")

    with cache.open(path) as reader:
        view = reader.static_view("Generator")
        count = reader.query(f'SELECT count(p_nom) AS n FROM "{view}"')
    assert int(count["n"].iloc[0]) > 0


def test_a_record_missing_a_store_file_is_kept_until_it_is_filled(
    cache: RecordCache, tmp_path: Path
) -> None:
    path, store = tmp_path / "net", tmp_path / "store"
    write_record_dir(dispatch_network(), path)
    store.mkdir()
    data = path / "attributes" / "p_nom.parquet"
    away = data.rename(tmp_path / "away.parquet")
    data.symlink_to(store / "blob")
    set_record_link_roots(lambda: store)
    try:
        with cache.open(path):
            pass
        with cache.open(path):
            assert cache.misses == 1
        away.rename(store / "blob")
        with cache.open(path) as reader:
            assert cache.misses == 2
            view = reader.static_view("Generator")
            count = reader.query(f'SELECT count(p_nom) AS n FROM "{view}"')
    finally:
        set_record_link_roots()
    assert int(count["n"].iloc[0]) > 0


def test_capacity_evicts_the_least_recently_used(
    cache: RecordCache, paths: list[Path]
) -> None:
    cache.set_capacity(1)
    with cache.open(paths[0]):
        pass
    with cache.open(paths[2]):
        pass
    before = cache.misses
    with cache.open(paths[0]):
        pass
    assert cache.misses == before + 1


def test_a_held_reader_outlives_its_eviction(
    cache: RecordCache, paths: list[Path]
) -> None:
    cache.set_capacity(1)
    held = cache.open(paths[0])
    view = held.static_view("Generator")
    with cache.open(paths[2]):
        pass
    count = held.query(f'SELECT count(*) AS n FROM "{view}"')
    assert int(count["n"].iloc[0]) > 0
    held.close()
    with pytest.raises(RecordReadError):
        held.query("SELECT 1")


def test_evicted_connection_closes_after_the_last_release(
    cache: RecordCache, paths: list[Path]
) -> None:
    cache.set_capacity(1)
    held = cache.open(paths[0])
    con = held.views.con
    with cache.open(paths[2]):
        pass
    con.execute("SELECT 1")
    held.close()
    with pytest.raises(Exception, match=r"(?i)closed|connection"):
        con.execute("SELECT 1")


def test_interleaved_readers_do_not_clash(
    cache: RecordCache, paths: list[Path]
) -> None:
    with cache.open(paths[0]) as one, cache.open(paths[0]) as two:
        first = one.statistics(QUERY)
        second = two.statistics(QUERY)
        again = one.statistics(QUERY)
    assert first.frame.equals(second.frame)
    assert first.frame.equals(again.frame)


def test_threads_share_one_record(cache: RecordCache, paths: list[Path]) -> None:
    errors: list[BaseException] = []
    frames = []

    def work() -> None:
        try:
            with cache.open(paths[0]) as reader:
                frames.append(reader.statistics(QUERY).frame)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(frames) == 8
    assert all(frame.equals(frames[0]) for frame in frames)
    assert cache.misses == 1


def test_a_slow_open_does_not_block_another_record(
    cache: RecordCache, paths: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.open(paths[0]).close()
    opening, finish = threading.Event(), threading.Event()
    real = shutil.copyfileobj

    def slow(*args: Any) -> None:
        opening.set()
        finish.wait(30)
        real(*args)

    monkeypatch.setattr(shutil, "copyfileobj", slow)
    miss = threading.Thread(target=lambda: cache.open(paths[1]).close())
    hit = threading.Thread(target=lambda: cache.open(paths[0]).close())
    miss.start()
    assert opening.wait(30)
    hit.start()
    hit.join(5)
    blocked = hit.is_alive()
    finish.set()
    miss.join()
    hit.join()
    assert not blocked


def test_module_door_is_one_shared_cache(paths: list[Path]) -> None:
    cache_module.clear_record_cache()
    with cache_module.open_record(paths[0]):
        pass
    before = cache_module._CACHE.misses
    with cache_module.open_record(paths[0]):
        pass
    assert cache_module._CACHE.misses == before
    cache_module.clear_record_cache()
