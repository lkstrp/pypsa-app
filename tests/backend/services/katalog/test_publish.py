"""Publishing to the Katalog, read back over its public address."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
import yaml

from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.katalog import KatalogIndex, parse_index
from pypsa_app.backend.services.katalog import publish
from tests.support.katalog import FakeKatalog, write_run

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime.now(UTC)


def read_index(fake: FakeKatalog) -> KatalogIndex:
    return parse_index(httpx.get(f"{fake.url}/index.json").content)


def fetch(fake: FakeKatalog, sha256: str) -> bytes:
    response = httpx.get(f"{fake.url}/objects/{sha256}")
    response.raise_for_status()
    return response.content


def stored(fake: FakeKatalog) -> dict[str, object]:
    """Every key of the bucket with its write time."""
    return {o.key: o.last_modified for o in fake.bucket.list_objects("")}


def run_publish(
    fake: FakeKatalog, *entries: Path, reason: str | None = None, dry_run=False
) -> publish.Plan:
    return publish.publish_runs(
        fake.bucket,
        list(entries),
        entries[0].parent,
        reason=reason,
        now=NOW,
        dry_run=dry_run,
    )


def edit(entry: Path, change) -> Path:
    data = yaml.safe_load(entry.read_text())
    change(data)
    entry.write_text(yaml.safe_dump(data, sort_keys=False))
    return entry


def test_publish_writes_entry_network_and_record(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    entry = write_run(tmp_path, "alpha", config={"co2": {2030: 100}})

    run_publish(katalog, entry)

    run = read_index(katalog).run("alpha")
    assert run is not None
    assert (run.title, run.config) == ("Run alpha", {"co2": {2030: 100}})
    [file] = run.files
    network = (tmp_path / "alpha" / file.path).read_bytes()
    assert fetch(katalog, file.sha256) == network
    assert file.record is not None
    assert file.record.path == "networks/solved_2030.record"
    assert "manifest.json" in {f.path for f in file.record.files}
    for part in file.record.files:
        data = fetch(katalog, part.sha256)
        assert (hashlib.sha256(data).hexdigest(), len(data)) == (part.sha256, part.size)
    manifest = next(f for f in file.record.files if f.path == "manifest.json")
    assert b"katalog/alpha/networks/solved_2030.nc" in fetch(katalog, manifest.sha256)
    assert file.sha256.encode() in fetch(katalog, manifest.sha256)


def test_a_second_publish_uploads_nothing(katalog: FakeKatalog, tmp_path: Path) -> None:
    entry = write_run(tmp_path, "alpha")
    run_publish(katalog, entry)
    before = read_index(katalog)
    written = stored(katalog)

    plan = run_publish(katalog, entry)

    assert plan.uploads == []
    assert read_index(katalog) == before
    assert stored(katalog) == written


def test_republishing_restores_an_object_the_bucket_lost(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    entry = write_run(tmp_path, "alpha")
    run_publish(katalog, entry)
    [file] = read_index(katalog).run("alpha").files
    katalog.drop_object(file.sha256)

    plan = run_publish(katalog, entry)

    assert [u.sha256 for u in plan.uploads] == [file.sha256]
    assert fetch(katalog, file.sha256) == (tmp_path / "alpha" / file.path).read_bytes()


def _h5(entry: Path) -> None:
    edit(entry, lambda d: d["files"][0].update(path="networks/solved_2030.h5"))


def _wrong_hash(entry: Path) -> None:
    edit(entry, lambda d: d["files"][0].update(sha256="0" * 64))


def _wrong_size(entry: Path) -> None:
    edit(entry, lambda d: d["files"][0].update(size=1))


def _unknown_quantity(entry: Path) -> None:
    edit(entry, lambda d: d.update(provides=["happiness"]))


def _unknown_model(entry: Path) -> None:
    edit(entry, lambda d: d.update(model="nothing"))


def _no_files(entry: Path) -> None:
    edit(entry, lambda d: d.update(files=[]))


def _not_netcdf(entry: Path) -> None:
    data = b"not a network"
    (entry.parent / "beta" / "networks" / "solved_2030.nc").write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    edit(entry, lambda d: d["files"][0].update(size=len(data), sha256=sha))


def _missing_file(entry: Path) -> None:
    (entry.parent / "beta" / "networks" / "solved_2030.nc").unlink()


@pytest.mark.parametrize(
    ("spoil", "says"),
    [
        (_h5, "HDF5"),
        (_wrong_hash, "hash"),
        (_wrong_size, "size"),
        (_unknown_quantity, "happiness"),
        (_unknown_model, "nothing"),
        (_no_files, "no files"),
        (_not_netcdf, "not a NetCDF"),
        (_missing_file, "missing"),
    ],
)
def test_publish_refuses_and_leaves_the_bucket_unchanged(
    katalog: FakeKatalog, tmp_path: Path, spoil, says: str
) -> None:
    good = write_run(tmp_path, "alpha")
    bad = write_run(tmp_path, "beta")
    spoil(bad)

    with pytest.raises(UnprocessableError, match=says) as refused:
        run_publish(katalog, good, bad)

    assert str(tmp_path) not in str(refused.value)
    assert stored(katalog) == {}


def test_changed_content_needs_a_higher_version_and_a_reason(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    run_publish(katalog, write_run(tmp_path, "alpha", version=2))
    old = read_index(katalog).run("alpha")
    written = stored(katalog)

    with pytest.raises(ConflictError, match="higher version"):
        run_publish(katalog, write_run(tmp_path, "alpha", version=2, title="New"))
    with pytest.raises(ConflictError, match="higher version"):
        run_publish(katalog, write_run(tmp_path, "alpha", version=1))
    newer = write_run(tmp_path, "alpha", version=3)
    with pytest.raises(UnprocessableError, match="reason"):
        run_publish(katalog, newer)
    assert stored(katalog) == written

    plan = run_publish(katalog, newer, reason="fixed costs")

    index = read_index(katalog)
    assert index.run("alpha").version == 3
    row = index.retired_version("alpha", 2)
    assert plan.retired == [row]
    assert (row.state, row.reason, row.date) == (
        "superseded",
        "fixed costs",
        NOW.date(),
    )
    assert {o.sha256 for o in row.objects} == {o.sha256 for o in old.objects()}


def test_withdraw_needs_a_reason_and_retires_the_run(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    entry = write_run(tmp_path, "alpha")
    run_publish(katalog, entry)

    with pytest.raises(UnprocessableError, match="reason"):
        katalog.withdraw("alpha", " ")
    with pytest.raises(NotFoundError, match="beta"):
        katalog.withdraw("beta", "gone")
    katalog.withdraw("alpha", "wrong inputs", now=NOW)

    index = read_index(katalog)
    assert index.runs == []
    row = index.retired_version("alpha", 1)
    assert (row.state, row.reason) == ("withdrawn", "wrong inputs")
    with pytest.raises(ConflictError, match="version"):
        run_publish(katalog, entry)

    run_publish(katalog, write_run(tmp_path, "alpha", version=2))
    assert read_index(katalog).run("alpha").version == 2


def test_objects_are_deleted_30_days_after_withdrawal(
    katalog: FakeKatalog, tmp_path: Path
) -> None:
    alpha = write_run(tmp_path, "alpha")
    beta = write_run(tmp_path, "beta")
    shared = (tmp_path / "alpha" / "networks" / "solved_2030.nc").read_bytes()
    (tmp_path / "beta" / "networks" / "solved_2030.nc").write_bytes(shared)
    edit(
        beta,
        lambda d: d["files"][0].update(
            size=len(shared), sha256=hashlib.sha256(shared).hexdigest()
        ),
    )
    run_publish(katalog, alpha, beta)
    [file] = read_index(katalog).run("alpha").files
    own = [p.sha256 for p in file.record.files if p.path == "manifest.json"]
    katalog.bucket.put_bytes("objects/" + "f" * 64, b"left by a broken publish")
    katalog.withdraw("alpha", "gone", now=NOW)

    plan = publish.clean(katalog.bucket, now=NOW + timedelta(days=29), dry_run=False)

    assert plan.deletions == []
    assert fetch(katalog, own[0])
    assert read_index(katalog).retired_version("alpha", 1).objects

    plan = publish.clean(katalog.bucket, now=NOW + timedelta(days=31), dry_run=False)

    assert {f"objects/{own[0]}", "objects/" + "f" * 64} <= set(plan.deletions)
    assert f"objects/{own[0]}" not in stored(katalog)
    assert "objects/" + "f" * 64 not in stored(katalog)
    assert read_index(katalog).retired_version("alpha", 1).objects == []
    assert fetch(katalog, file.sha256) == shared


def test_a_dry_run_changes_nothing(katalog: FakeKatalog, tmp_path: Path) -> None:
    run_publish(katalog, write_run(tmp_path, "alpha"))
    unnamed = "objects/" + "f" * 64
    katalog.bucket.put_bytes(unnamed, b"left by a broken publish")
    written = stored(katalog)
    later = NOW + timedelta(days=31)
    newer = write_run(tmp_path, "alpha", version=2)

    plan = run_publish(katalog, newer, reason="r", dry_run=True)
    assert plan.uploads
    assert [r.version for r in plan.retired] == [1]
    assert plan.index.run("alpha").version == 2
    assert publish.withdraw_run(
        katalog.bucket, "alpha", reason="r", now=later, dry_run=True
    ).retired
    plan = publish.clean(katalog.bucket, now=later, dry_run=True)
    assert plan.deletions == [unnamed]

    assert stored(katalog) == written


def test_publish_refuses_an_index_changed_meanwhile(
    katalog: FakeKatalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_publish(katalog, write_run(tmp_path, "alpha"))
    upload = katalog.bucket.upload_file

    def upload_while_another_publishes(*args) -> None:
        katalog.bucket.put_bytes("index.json", b"another index")
        upload(*args)

    monkeypatch.setattr(katalog.bucket, "upload_file", upload_while_another_publishes)

    with pytest.raises(ConflictError, match="changed"):
        run_publish(katalog, write_run(tmp_path, "beta"))

    assert katalog.bucket.get_bytes("index.json") == b"another index"


@pytest.mark.parametrize("dry_run", [False, True])
def test_publish_refuses_a_bucket_that_holds_other_objects(
    katalog: FakeKatalog,
    tmp_path: Path,
    dry_run: bool,  # noqa: FBT001
) -> None:
    katalog.bucket.put_bytes("objects/" + "f" * 64, b"somebody's blob")
    before = stored(katalog)

    with pytest.raises(ConflictError, match="KATALOG_S3_BUCKET"):
        publish.publish_runs(
            katalog.bucket,
            [write_run(tmp_path, "alpha")],
            tmp_path,
            reason=None,
            now=NOW + timedelta(days=31),
            dry_run=dry_run,
        )

    assert stored(katalog) == before


def test_clean_and_withdraw_without_an_index_delete_nothing(
    katalog: FakeKatalog,
) -> None:
    katalog.bucket.put_bytes("objects/" + "f" * 64, b"somebody's blob")
    before = stored(katalog)
    later = NOW + timedelta(days=31)

    assert publish.clean(katalog.bucket, now=later, dry_run=False).deletions == []
    with pytest.raises(NotFoundError):
        katalog.withdraw("alpha", "gone", now=later)

    assert stored(katalog) == before


def test_an_interrupted_first_publish_can_be_run_again(
    katalog: FakeKatalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = write_run(tmp_path, "alpha")
    put = katalog.bucket.put_bytes

    def lose_the_index(key: str, data: bytes, **kwargs) -> None:
        if b'"alpha"' in data:
            msg = "connection lost"
            raise OSError(msg)
        put(key, data, **kwargs)

    monkeypatch.setattr(katalog.bucket, "put_bytes", lose_the_index)
    with pytest.raises(OSError, match="connection lost"):
        run_publish(katalog, entry)
    monkeypatch.undo()

    run_publish(katalog, entry)

    [file] = read_index(katalog).run("alpha").files
    assert fetch(katalog, file.sha256)


def test_files_block_lists_the_networks_of_a_run(tmp_path: Path) -> None:
    write_run(tmp_path, "alpha", horizons=(2030, 2040))

    block = yaml.safe_load(publish.files_block(tmp_path / "alpha"))["files"]

    assert [(f["path"], f["horizon"]) for f in block] == [
        ("networks/solved_2030.nc", 2030),
        ("networks/solved_2040.nc", 2040),
    ]
    data = (tmp_path / "alpha" / block[0]["path"]).read_bytes()
    assert block[0]["size"] == len(data)
    assert block[0]["sha256"] == hashlib.sha256(data).hexdigest()


def test_files_block_refuses_a_directory_without_networks(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match=r"no \.nc file"):
        publish.files_block(tmp_path)
