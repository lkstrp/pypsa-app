"""A loopback HTTP server that dribbles its response headers a byte at a time."""

from __future__ import annotations

import socket
import threading
import time
import types
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest

_HEAD = b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 200


@contextmanager
def header_drip_server() -> Iterator[str]:
    """Yield the base URL of a server that never finishes its response headers."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    stop = threading.Event()

    def drip() -> None:
        conn, _ = server.accept()
        conn.recv(4096)
        for byte in _HEAD:
            if stop.is_set():
                break
            try:
                conn.sendall(bytes([byte]))
            except OSError:
                break
            time.sleep(0.05)
        conn.close()

    threading.Thread(target=drip, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"
    finally:
        stop.set()
        server.close()


def run_clock_fast(
    monkeypatch: pytest.MonkeyPatch, module: object, factor: int
) -> None:
    """Make `module`'s `time.monotonic` run `factor` times faster."""
    real = time.monotonic
    monkeypatch.setattr(
        module, "time", types.SimpleNamespace(monotonic=lambda: real() * factor)
    )
