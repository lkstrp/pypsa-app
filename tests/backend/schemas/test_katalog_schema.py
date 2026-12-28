"""The Katalog entry and index parsers."""

import datetime as dt
import json
from typing import Any

import pytest
import yaml

from pypsa_app.backend.schemas.katalog import parse_index, parse_source_entry

DIGEST = "a" * 64
OTHER = "b" * 64


def entry(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "alpha",
        "version": 1,
        "model": "pypsa-eur",
        "title": "Alpha",
        "description": "A run.",
        "contributor": "Somebody",
        "countries": 2,
        "regions": 4,
        "resolution": "3-hourly",
        "sectors": ["power"],
        "foresight": "myopic",
        "horizons": [2030],
        "weather_year": 2013,
        "carbon": None,
        "provides": ["system-cost"],
        "limitations": [],
        "known_issues": [],
        "source": {"repository": "https://example.org/model", "commit": "c" * 40},
        "solved": None,
        "estimate": None,
        "config": {"run": {"name": "alpha"}},
        "files": [run_file()],
    }
    return base | changes


def run_file(**changes: Any) -> dict[str, Any]:
    base = {
        "path": "networks/solved_2030.nc",
        "horizon": 2030,
        "size": 10,
        "sha256": DIGEST,
    }
    return base | changes


def record(**changes: Any) -> dict[str, Any]:
    part = {"path": "manifest.json", "size": 3, "sha256": OTHER}
    return {"path": "records/solved_2030", "format": 3, "files": [part]} | changes


def source(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data)


def index(*runs: dict[str, Any], **changes: Any) -> bytes:
    base = {"schema_version": 1, "runs": list(runs), "retired": []}
    return json.dumps(base | changes).encode()


def retired(**changes: Any) -> dict[str, Any]:
    base = {
        "id": "alpha",
        "version": 1,
        "model": "pypsa-eur",
        "state": "withdrawn",
        "date": "2026-12-01",
        "reason": "Wrong demand.",
        "objects": [{"sha256": OTHER, "size": 7}],
    }
    return base | changes


@pytest.mark.parametrize(
    "data",
    [
        entry(extra=1),
        entry(source={"repository": "r", "commit": "c" * 40, "extra": 1}),
        entry(files=[run_file(extra=1)]),
        entry(files=[run_file(record=record())]),
    ],
    ids=["top", "source", "file", "record"],
)
def test_repo_yaml_with_an_unknown_key_or_a_record_is_refused(
    data: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match=r"extra|record"):
        parse_source_entry(source(data))


@pytest.mark.parametrize("text", ["id: [", "- a list\n"], ids=["syntax", "list"])
def test_repo_yaml_that_is_no_entry_is_a_value_error(text: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        parse_source_entry(text)


def test_an_index_ignores_unknown_keys() -> None:
    run = entry(added_later=1, files=[run_file(added_later=2)])

    parsed = parse_index(index(run, added_later=3))

    assert [r.id for r in parsed.runs] == ["alpha"]


def test_an_index_of_another_schema_version_is_refused() -> None:
    with pytest.raises(ValueError, match="schema_version"):
        parse_index(index(entry(), schema_version=2))


@pytest.mark.parametrize(
    "path",
    [
        "../solved.nc",
        "networks/../../solved.nc",
        "/networks/solved.nc",
        "networks\\solved.nc",
        "networks//solved.nc",
        "./solved.nc",
        "networks/.solved.nc",
        ".cache/solved.nc",
        "",
        "networks/solved.h5",
    ],
)
def test_an_unsafe_or_non_netcdf_file_path_is_refused(path: str) -> None:
    with pytest.raises(ValueError, match="path"):
        parse_index(index(entry(files=[run_file(path=path)])))


@pytest.mark.parametrize("path", ["../x.parquet", "/x.parquet", "a\\b", "x.h5"])
def test_an_unsafe_record_path_is_refused(path: str) -> None:
    part = {"path": path, "size": 3, "sha256": OTHER}
    for bad in (record(files=[part]), record(path=path)):
        with pytest.raises(ValueError, match="path"):
            parse_index(index(entry(files=[run_file(record=bad)])))


@pytest.mark.parametrize("run_id", ["Alpha", "-alpha", "a/b", "..", "alpha\n"])
def test_an_id_outside_the_pattern_is_refused(run_id: str) -> None:
    with pytest.raises(ValueError, match="id"):
        parse_index(index(entry(id=run_id)))


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 0},
        {"source": {"repository": "r", "commit": "main"}},
        {"files": [run_file(horizon=2040)]},
        {"files": [run_file(), run_file()]},
        {"files": [run_file(sha256="A" * 64)]},
    ],
    ids=["version", "commit", "horizon", "same-path", "digest"],
)
def test_an_inconsistent_run_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011
        parse_index(index(entry(**changes)))


def test_two_runs_with_one_id_are_refused() -> None:
    with pytest.raises(ValueError, match="alpha"):
        parse_index(index(entry(), entry(version=2)))


def test_one_digest_with_two_sizes_is_refused() -> None:
    in_a_run = entry(files=[run_file(), run_file(path="b.nc", size=11)])
    across_runs = [entry(), entry(id="beta", files=[run_file(size=11)])]
    with_retired = index(
        entry(), retired=[retired(objects=[{"sha256": DIGEST, "size": 11}])]
    )

    with pytest.raises(ValueError, match="two sizes"):
        parse_source_entry(source(in_a_run))
    with pytest.raises(ValueError, match="two sizes"):
        parse_index(index(*across_runs))
    with pytest.raises(ValueError, match="two sizes"):
        parse_index(with_retired)


def test_an_index_names_its_runs_and_retired_versions() -> None:
    run = entry(version=2, files=[run_file(record=record())])
    old = retired(objects=[{"sha256": "d" * 64, "size": 7}])

    parsed = parse_index(index(run, retired=[old]))

    assert parsed.run("alpha") == parsed.runs[0]
    assert parsed.run("beta") is None
    assert parsed.retired_version("alpha", 1) == parsed.retired[0]
    assert parsed.retired_version("alpha", 2) is None
    assert parsed.named() == {DIGEST: 10, OTHER: 3, "d" * 64: 7}


def test_year_keys_of_a_config_survive_the_json_index() -> None:
    config = {"costs": {"co2": {2030: 100}}, "list": [{2040: "vopt"}]}
    written = parse_source_entry(source(entry(config=config)))
    published = json.dumps(
        {"schema_version": 1, "runs": [written.model_dump(mode="json")], "retired": []}
    )

    assert parse_index(published.encode()).runs[0].config == config


@pytest.mark.parametrize(
    "config",
    [
        {"links": {"p_nom_max": float("inf")}},
        {"lines": {"types": {220.0: "Al/St"}}},
        {"snapshots": {"start": dt.date(2013, 1, 1)}},
    ],
    ids=["infinity", "number-key", "date"],
)
def test_a_config_the_json_index_would_change_is_refused(
    config: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="alpha: the config holds"):
        parse_source_entry(source(entry(config=config)))
