"""Shared HTTP streaming helpers.

Below the route layer: any route that reads an incoming upload in chunks uses these
rather than defining its own copy.
"""

from collections.abc import Iterator

from fastapi import UploadFile

# Bytes the app origin still serves must never be sniffed into something executable.
NOSNIFF = {"X-Content-Type-Options": "nosniff"}


def iter_upload_file(file: UploadFile) -> Iterator[bytes]:
    """Read ``file`` in chunks of at most 8192 bytes."""
    while chunk := file.file.read(8192):
        yield chunk
