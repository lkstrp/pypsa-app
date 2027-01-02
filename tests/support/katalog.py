"""A fake public Katalog: the publish command's bucket, served over HTTP."""

from __future__ import annotations

import hashlib
import os
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
import yaml

from pypsa_app.backend.services.katalog import publish
from tests.support.hubstore import hub_bucket
from tests.support.s3 import store_bucket
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket

_MOVED = "/moved"


def _write_network(path: Path, name: str, horizon: int) -> None:
    n = pypsa.Network(name=name)
    n.set_snapshots(pd.date_range(f"{horizon}-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", "bus", carrier="AC")
    n.add("Generator", "gas", bus="bus", carrier="gas", p_nom=10.0)
    n.add("Load", "load", bus="bus", p_set=1.0)
    n.export_to_netcdf(path)


def write_run(
    root: Path,
    run_id: str,
    *,
    horizons: tuple[int, ...] = (2030,),
    version: int = 1,
    **fields: Any,
) -> Path:
    """Write the entry `root/<run_id>.yaml` and its networks, return the entry.

    The networks' bytes follow from the run, version and horizon. `fields`
    override the entry's keys.
    """
    networks = root / run_id / "networks"
    networks.mkdir(parents=True, exist_ok=True)
    files = []
    for horizon in horizons:
        path = networks / f"solved_{horizon}.nc"
        _write_network(path, f"{run_id}-v{version}-{horizon}", horizon)
        data = path.read_bytes()
        files.append(
            {
                "path": f"networks/{path.name}",
                "horizon": horizon,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    entry = {
        "id": run_id,
        "version": version,
        "model": "pypsa-eur",
        "title": f"Run {run_id}",
        "description": "A fixture run.",
        "contributor": "tests",
        "countries": 1,
        "regions": 1,
        "resolution": "hourly",
        "sectors": ["power"],
        "foresight": "myopic",
        "horizons": list(horizons),
        "weather_year": 2013,
        "carbon": None,
        "provides": ["system-cost"],
        "limitations": [],
        "known_issues": [],
        "source": {"repository": "https://example.org/model", "commit": "a" * 40},
        "solved": None,
        "estimate": None,
        "config": {"planning_horizons": list(horizons)},
        "files": files,
    } | fields
    path = root / f"{run_id}.yaml"
    path.write_text(yaml.safe_dump(entry, sort_keys=False))
    return path


class FakeKatalog:
    """A published Katalog at `url`, read-only over HTTP.

    `requests` lists the path of every request received, `connections` the client
    addresses they came from, and `on_request` is called with each path.
    """

    def __init__(self, bucket: Bucket) -> None:
        self.bucket = bucket
        self.requests: list[str] = []
        self.connections: set[tuple[str, int]] = set()
        self.on_request: Callable[[str], None] | None = None
        self._index: bytes | None = None
        self._redirect = False
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def publish(
        self, *runs: Path, reason: str | None = None, now: datetime | None = None
    ) -> None:
        """Publish entries of `write_run`, all under one root."""
        publish.publish_runs(
            self.bucket,
            list(runs),
            runs[0].parent,
            reason=reason,
            now=now or datetime.now(UTC),
            dry_run=False,
        )
        self._index = None

    def publish_kept(
        self, entry: Path, kept: Path, *, reason: str | None = None
    ) -> None:
        """Publish `entry`, converting only on the first call for `kept`.

        `kept` holds the bucket's objects for the later calls, which must publish
        the same entry onto the same bucket content.
        """
        if kept.is_dir():
            for path in kept.rglob("*"):
                if path.is_file():
                    key = path.relative_to(kept).as_posix()
                    self.bucket.put_bytes(key, path.read_bytes())
            self._index = None
            return
        self.publish(entry, reason=reason)
        staged = kept.with_name(f"{kept.name}.staged")
        for obj in self.bucket.list_objects(""):
            path = staged / obj.key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.bucket.get_bytes(obj.key))
        staged.rename(kept)

    def withdraw(self, run_id: str, reason: str, now: datetime | None = None) -> None:
        publish.withdraw_run(
            self.bucket,
            run_id,
            reason=reason,
            now=now or datetime.now(UTC),
            dry_run=False,
        )
        self._index = None

    def serve_index(self, data: bytes) -> None:
        """Serve `data` as the index until the next publish or withdrawal."""
        self._index = data

    def redirect(self) -> None:
        """Answer every request with a redirect to the same content."""
        self._redirect = True

    def stop(self) -> None:
        if self._thread.is_alive():
            self._server.shutdown()
            self._server.server_close()
            self._thread.join()

    def swap_object(self, sha256: str, data: bytes) -> None:
        self.bucket.put_bytes(publish.OBJECTS + sha256, data)

    def drop_object(self, sha256: str) -> None:
        self.bucket.delete_keys([publish.OBJECTS + sha256])

    def _serve(self, path: str) -> tuple[int, dict[str, str], bytes]:
        self.requests.append(path)
        if self.on_request is not None:
            self.on_request(path)
        if self._redirect and not path.startswith(_MOVED):
            return 302, {"Location": _MOVED + path}, b""
        key = path.removeprefix(_MOVED).lstrip("/")
        data = None
        if key == publish.INDEX_KEY and self._index is not None:
            data = self._index
        elif key == publish.INDEX_KEY or key.startswith(publish.OBJECTS):
            data = self.bucket.get_bytes(key)
        return (404, {}, b"") if data is None else (200, {}, data)


def _handler(katalog: FakeKatalog) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        # Keeps a connection open between requests.
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            katalog.connections.add(self.client_address)
            status, headers, body = katalog._serve(self.path)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    return Handler


# The fixture knowledge tree's model and pin.
_REFERENCE_PIN = "ee7c6d86e475ee17a6af6d49ebf5ba8118b16723"


def publish_reference(
    katalog: FakeKatalog, root: Path, run_id: str = "base", **fields: Any
) -> Path:
    """Publish a study reference run of the fixture model and read the fake Katalog.

    The knowledge tree must be the fixture one.
    """
    fields = {
        "model": "alpha",
        "provides": [],
        "source": {"repository": "https://example.org/a", "commit": _REFERENCE_PIN},
        "config": {"foresight": "myopic"},
    } | fields
    entry = write_run(root, run_id, **fields)
    katalog.publish(entry)
    settings_override(katalog={"url": katalog.url})
    return entry


def age_copy(data_dir: Path) -> None:
    """Make every stored index copy and failure an hour old, so a read is due."""
    for path in (data_dir / "katalog").glob("*/*"):
        mtime = path.stat().st_mtime - 3600
        os.utime(path, (mtime, mtime))


@pytest.fixture
def mode() -> str:
    """The deployment mode `db` runs in, local or server; parametrize to choose."""
    return "local"


@pytest.fixture
def settings_overrides(mode: str) -> dict[str, object]:
    """Local mode has no postgres leg, which would run it as a server."""
    return {"mode": "local"} if mode == "local" else {}


@pytest.fixture
def db(
    engine_db: Session, mode: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Session]:
    """The app's session, with a store bucket in server mode."""
    if mode == "local":
        yield engine_db
        return
    for _ in hub_bucket(monkeypatch):
        yield engine_db


@pytest.fixture
def katalog(tmp_path: Path) -> Iterator[FakeKatalog]:
    """An empty fake Katalog on its own bucket."""
    with store_bucket("katalog") as bucket:
        fake = FakeKatalog(bucket)
        try:
            yield fake
        finally:
            fake.stop()
