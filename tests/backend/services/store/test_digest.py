"""The memoized content hash never pairs one file's stamp with another's bytes."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.services.store.digest import content_digest, file_stamp
from tests.support.memo_cache import MemoCache

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path


class ActOnLookup(MemoCache):
    """Runs `act` at the first lookup, which sits between the stat and the hash."""

    def __init__(self) -> None:
        super().__init__()
        self.act: Callable[[], object] | None = None

    def get(self, key: str) -> Any:
        act, self.act = self.act, None
        if act is not None:
            act()
        return super().get(key)


@pytest.fixture
def memo() -> Iterator[ActOnLookup]:
    memo = ActOnLookup()
    cache_module.service.install(memo)
    yield memo
    cache_module.service.reset()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_a_directory_swapped_in_before_the_hash_keeps_stamp_and_digest_paired(
    tmp_path: Path, memo: ActOnLookup
) -> None:
    live, other = tmp_path / "data", tmp_path / "other"
    for folder, data in ((live, b"genuine"), (other, b"swapped")):
        folder.mkdir()
        (folder / "x.csv").write_bytes(data)
    path = live / "x.csv"
    genuine = file_stamp(path)

    def swap() -> None:
        live.rename(tmp_path / "aside")
        other.rename(live)

    memo.act = swap

    assert content_digest(path) == (genuine, _sha(b"genuine"))
    assert content_digest(path) == (file_stamp(path), _sha(b"swapped"))


def test_a_file_written_while_it_is_hashed_leaves_no_memo(
    tmp_path: Path, memo: ActOnLookup
) -> None:
    path = tmp_path / "x.csv"
    path.write_bytes(b"one")
    before = file_stamp(path)
    memo.act = lambda: path.write_bytes(b"longer")

    stamp, _digest = content_digest(path)

    assert stamp == before
    assert memo.store == {}
    assert content_digest(path) == (file_stamp(path), _sha(b"longer"))
