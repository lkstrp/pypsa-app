"""`remote_network`: a hash-checked download into the pypsa cache."""

import hashlib
from pathlib import Path

import pytest

from tests.support import remote_networks

PAYLOAD = b"network bytes"


@pytest.fixture
def pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cache = tmp_path / "cache"
    monkeypatch.setattr(remote_networks, "_cache_dir", lambda: cache / "pypsa-app")
    source = tmp_path / "source.nc"
    source.write_bytes(PAYLOAD)

    def write(sha256: str) -> None:
        pin_file = tmp_path / "remote.toml"
        pin_file.write_text(f'[demo]\nurl = "{source.as_uri()}"\nsha256 = "{sha256}"\n')
        monkeypatch.setattr(remote_networks, "PIN_FILE", pin_file)

    return cache / "pypsa-app", write


def test_a_cached_file_is_not_fetched_again(pin, monkeypatch) -> None:
    cache, write = pin
    write(hashlib.sha256(PAYLOAD).hexdigest())

    target = remote_networks.remote_network("demo")
    assert target.parent == cache
    assert target.read_bytes() == PAYLOAD

    def fail(*args, **kwargs):
        raise AssertionError("fetched twice")

    monkeypatch.setattr(remote_networks, "urlretrieve", fail)
    assert remote_networks.remote_network("demo") == target


def test_a_hash_mismatch_raises_and_leaves_no_file(pin) -> None:
    cache, write = pin
    wrong = "0" * 64
    write(wrong)

    with pytest.raises(ValueError, match=wrong) as err:
        remote_networks.remote_network("demo")

    assert wrong in str(err.value)
    assert hashlib.sha256(PAYLOAD).hexdigest() in str(err.value)
    assert list(cache.iterdir()) == []


def test_a_changed_pin_is_fetched_again(pin) -> None:
    _, write = pin
    write(hashlib.sha256(PAYLOAD).hexdigest())
    first = remote_networks.remote_network("demo")

    write("0" * 64)

    with pytest.raises(ValueError, match="0" * 64):
        remote_networks.remote_network("demo")
    assert first.exists()
