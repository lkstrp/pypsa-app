"""The render cache: one entry per project, definition and the bytes drawn from."""

from __future__ import annotations

import hashlib
import json
import shutil
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.schemas.charts import ChartPayload, TableData
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.bind import bind, materialize_present
from pypsa_app.backend.services.charts.bound import Bound, combine
from pypsa_app.backend.services.charts.cache import (
    ENGINE_SALT,
    cache_key,
    cached_payload,
)
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.render import render_cached
from pypsa_app.backend.workdir.networks import record_version
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.services.charts.helpers import file_bound
from tests.backend.services.charts.inputs import write_grid, write_tif
from tests.support.memo_cache import MemoCache, installed_memo_cache
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    cache.lru.current()._store.clear()
    with installed_memo_cache() as memo:
        yield memo


def _payload(tag: str) -> ChartPayload:
    data = TableData(columns=["a"], rows=[[tag]], encoding={"x": "a"})
    return ChartPayload(data=data, unit="", notes=[], carriers={}, title=None)


class Draws:
    """Draws the text of the bound file, and counts how often."""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self, bound: Bound) -> ChartPayload:
        self.count += 1
        [local] = bound.locals.values()
        return _payload(local.read_text())


def _cached(bound: Bound, draw: Callable[[Bound], ChartPayload]) -> str:
    payload = cached_payload(
        {"source": "table"}, bound, draw, model=ChartPayload, prefix="chart"
    )
    assert isinstance(payload.data, TableData)
    return str(payload.data.rows[0][0])


def test_the_same_content_hits_the_cache_and_changed_content_misses(
    tmp_path: Path,
) -> None:
    path, draw = tmp_path / "x.csv", Draws()
    path.write_text("one")
    assert _cached(file_bound({"x.csv": path}), draw) == "one"
    assert _cached(file_bound({"x.csv": path}), draw) == "one"
    assert draw.count == 1
    path.write_text("two")
    assert _cached(file_bound({"x.csv": path}), draw) == "two"
    assert draw.count == 2


def test_two_projects_with_the_same_file_each_draw_their_own(tmp_path: Path) -> None:
    path, draw = tmp_path / "x.csv", Draws()
    path.write_text("one")
    for project_id in ("a", "b", "a", "b"):
        assert _cached(file_bound({"x.csv": path}, project_id), draw) == "one"
    assert draw.count == 2


def test_the_key_hashes_the_salt_project_definition_version_and_tiles() -> None:
    dump = {"source": "table"}
    digest = hashlib.sha256(
        json.dumps([ENGINE_SALT, "p", dump, "v1", "none"], sort_keys=True).encode()
    ).hexdigest()

    assert cache_key("p", dump, "v1", "chart") == f"chart:{digest}"
    assert ENGINE_SALT == "18"


def test_a_directory_swapped_in_for_the_draw_only_is_not_kept(
    tmp_path: Path, memo: MemoCache
) -> None:
    live, other, aside = (tmp_path / name for name in ("data", "other", "aside"))
    for folder, text in ((live, "genuine"), (other, "false")):
        folder.mkdir()
        (folder / "x.csv").write_text(text)
    bound = file_bound({"data/x.csv": live / "x.csv"})
    draw = Draws()

    def swapped_back(inner: Bound) -> ChartPayload:
        payload = draw(inner)
        live.rename(other)
        aside.rename(live)
        return payload

    live.rename(aside)
    other.rename(live)
    assert _cached(bound, swapped_back) == "false"

    assert memo.store == {}
    assert _cached(bound, draw) == "genuine"


def test_a_file_replaced_during_the_draw_does_not_reach_it(tmp_path: Path) -> None:
    path, draw = tmp_path / "x.csv", Draws()
    path.write_text("genuine")
    bound = file_bound({"x.csv": path})

    def replaced(inner: Bound) -> ChartPayload:
        path.write_text("false")
        return draw(inner)

    assert _cached(bound, replaced) == "genuine"


@pytest.mark.parametrize("leave", ["rewritten", "removed"])
def test_a_record_changed_during_the_draw_is_not_kept(
    tmp_path: Path, memo: MemoCache, leave: str
) -> None:
    record = tmp_path / "n.record"
    record.mkdir()
    manifest = record / "manifest.json"
    manifest.write_text("one")
    version = combine(("n.record",), [record_version(record)])
    bound = Bound("p", "records", ("n.record",), version, {"n.record": record})

    def changed(_bound: Bound) -> ChartPayload:
        if leave == "removed":
            manifest.unlink()
        else:
            manifest.write_text("two")
        return _payload("torn")

    assert _cached(bound, changed) == "torn"
    assert memo.store == {}
    manifest.write_text("one")
    assert _cached(bound, lambda _: _payload("whole")) == "whole"
    assert _cached(bound, changed) == "whole"


# --- through bind and the real readers ----------------------------------------


def _csv(path: Path, *, other: bool) -> None:
    path.write_text(f"name,cost\nwind,{20 if other else 10}\n")


def _netcdf(path: Path, *, other: bool) -> None:
    path.unlink(missing_ok=True)
    write_grid(path, times=1, lon=(20.5, 21.5) if other else (0.5, 1.5))


def _geotiff(path: Path, *, other: bool) -> None:
    write_tif(path, west=20 if other else 0)


_BAR = {
    "source": "table",
    "form": "bar",
    "query": {"x": "name", "value": "cost"},
    "files": ["data/x.csv"],
}


def _grid(file: str) -> dict[str, Any]:
    return {"source": "grid", "query": {}, "files": [file]}


_FILES = [
    pytest.param(_BAR, _csv, id="csv"),
    pytest.param(_grid("data/x.tif"), _geotiff, id="geotiff"),
    pytest.param(_grid("data/x.nc"), _netcdf, id="netcdf"),
]


def _bound(db: Any, project: Project, definition: ChartDefinition) -> Bound:
    return materialize_present(project, bind(db, project, definition))


@pytest.mark.parametrize(("raw", "write"), _FILES)
def test_a_file_replaced_before_the_draw_is_not_kept_under_the_old_hash(
    store_env, raw: dict[str, Any], write: Callable[..., None], memo: MemoCache
) -> None:
    db, _user, project = store_env
    definition = parse_definition(raw)
    path = put_file(project, raw["files"][0])
    write(path, other=False)
    bound = _bound(db, project, definition)
    genuine = render_definition(definition, bound)
    original = path.with_name("original")
    shutil.copy(path, original)
    write(path, other=True)
    other = render_cached(definition, bound)

    assert other.data != genuine.data
    assert not [key for key in memo.store if key.startswith("chart:")]
    assert render_cached(definition, _bound(db, project, definition)).data == other.data
    original.replace(path)
    assert (
        render_cached(definition, _bound(db, project, definition)).data == genuine.data
    )


def test_a_file_named_like_the_hash_of_another_does_not_hit_its_entry(
    store_env,
) -> None:
    db, _user, project = store_env
    definition = parse_definition(_BAR)
    path = put_file(project, "data/x.csv")
    _csv(path, other=False)
    genuine = render_cached(definition, _bound(db, project, definition))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.unlink()
    _csv(project_dir(project) / "data" / digest, other=True)
    path.symlink_to(digest)

    false = render_cached(definition, _bound(db, project, definition))

    assert false.data != genuine.data
