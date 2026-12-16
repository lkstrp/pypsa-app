"""`fetch_network`: a hash-checked download into a shared cache."""

import hashlib
from pathlib import Path

import pytest

from console.evals import networks

PAYLOAD = b"network bytes"
PIN = {
    "url": "https://example.test/a.nc",
    "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
}


@pytest.fixture
def fake_download(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def download(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(PAYLOAD)

    monkeypatch.setattr(networks, "_download", download)
    return calls


def test_a_cached_file_is_not_fetched_again(tmp_path: Path, fake_download) -> None:
    pin = {
        "url": "https://example.test/a.nc",
        "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
    }

    first = networks.fetch_network("demo", pin, tmp_path)
    assert networks.fetch_network("demo", pin, tmp_path) == first
    assert first.read_bytes() == PAYLOAD
    assert len(fake_download) == 1


def test_a_changed_pin_is_fetched_again(tmp_path: Path, fake_download) -> None:
    pin = {
        "url": "https://example.test/a.nc",
        "sha256": hashlib.sha256(PAYLOAD).hexdigest(),
    }
    networks.fetch_network("demo", pin, tmp_path)
    wrong = "0" * 64

    with pytest.raises(ValueError, match=wrong):
        networks.fetch_network(
            "demo", {"url": "https://example.test/b.nc", "sha256": wrong}, tmp_path
        )
    assert len(fake_download) == 2
