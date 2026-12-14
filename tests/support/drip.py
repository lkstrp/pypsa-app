"""A loopback HTTP server that dribbles its response a byte at a time."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


_HEAD = b"HTTP/1.1 200 OK\r\nX-Pad: " + b"a" * 200
# No Content-Length, so the body ends when the connection closes.
_OPEN_BODY = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"


@contextmanager
def header_drip_server(*, body: bool = False) -> Iterator[str]:
    """Yield the base URL of a server that never finishes its response headers.

    With `body`, the headers arrive whole and the close-framed body drips instead.
    """
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    stop = threading.Event()

    def drip() -> None:
        conn, _ = server.accept()
        conn.recv(4096)
        if body:
            conn.sendall(_OPEN_BODY)
        for byte in b"x" * 400 if body else _HEAD:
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
