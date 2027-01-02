"""The shared config dict helpers in `backend/workflows/config.py`."""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.workflows.config import (
    MISSING,
    deep_get,
    deep_merge,
    deep_set,
    first_present,
    layered_get,
    load_yaml,
    read_config_text,
)
from runner.sitetier import tier_root
from tests.support.fifo import call_without_blocking
from tests.support.site_tier import stock


def test_merge_recurses_and_replaces_lists() -> None:
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 1}
    merged = deep_merge(base, {"a": {"y": [3]}, "c": 2})
    assert merged == {"a": {"x": 1, "y": [3]}, "b": 1, "c": 2}


def test_merge_mutates_neither_input() -> None:
    base = {"a": {"x": 1}, "l": [1]}
    overlay = {"a": {"z": [2]}}
    merged = deep_merge(base, overlay)
    merged["a"]["x"] = 9
    merged["a"]["z"].append(3)
    merged["l"].append(2)
    assert base == {"a": {"x": 1}, "l": [1]}
    assert overlay == {"a": {"z": [2]}}


def test_merge_replaces_scalar_with_dict_and_dict_with_scalar() -> None:
    assert deep_merge({"a": 1}, {"a": {"b": 2}}) == {"a": {"b": 2}}
    assert deep_merge({"a": {"b": 2}}, {"a": 1}) == {"a": 1}


@pytest.mark.parametrize(
    ("cfg", "path", "expected"),
    [
        ({"a": {"b": 1}}, "a.c", MISSING),
        ({"a": {"b": 1}}, "x", MISSING),
        ({"a": {"b": 1}}, "a.b.c", MISSING),
        ({"a": {"b": None}}, "a.b", None),
        ({"co2_budget": {2030: 0.5}}, "co2_budget.2030", 0.5),
        ({"co2_budget": {2030: 0.5}}, "co2_budget.2040", MISSING),
        ({"co2_budget": {"2030": "str", 2030: "int"}}, "co2_budget.2030", "str"),
    ],
    ids=[
        "absent-leaf",
        "absent-root",
        "scalar-intermediate",
        "null-value",
        "int-key",
        "absent-int-key",
        "string-key-wins-over-int-key",
    ],
)
def test_get_resolves_a_dotted_path(cfg: dict, path: str, expected: Any) -> None:
    assert deep_get(cfg, path) is expected or deep_get(cfg, path) == expected


def test_set_creates_nested_dicts() -> None:
    cfg: dict[str, Any] = {}
    deep_set(cfg, "a.b.c", 1)
    assert cfg == {"a": {"b": {"c": 1}}}


def test_set_overwrites_scalar_intermediate_and_leaf() -> None:
    cfg: dict[str, Any] = {"a": 1, "x": {"y": 1}}
    deep_set(cfg, "a.b", 2)
    deep_set(cfg, "x.y", 3)
    assert cfg == {"a": {"b": 2}, "x": {"y": 3}}


def test_first_present_picks_first_existing_candidate(tmp_path: Path) -> None:
    (tmp_path / "b.yaml").write_text("")
    (tmp_path / "c.yaml").write_text("")
    assert first_present(tmp_path, ["a.yaml", "b.yaml", "c.yaml"]) == "b.yaml"


def test_first_present_returns_none_when_absent(tmp_path: Path) -> None:
    (tmp_path / "dir.yaml").mkdir()
    assert first_present(tmp_path, ["a.yaml", "dir.yaml"]) is None


def test_deep_set_writes_a_year_as_the_int_key_the_template_holds() -> None:
    defaults = {"sector": {"share": {2020: 0, 2030: 0.1, 2050: 1}}}
    cfg: dict[Any, Any] = {}
    deep_set(cfg, "sector.share.2030", 0.2, like=defaults)
    deep_set(cfg, "sector.share.2035", 0.3, like=defaults)

    assert cfg == {"sector": {"share": {2030: 0.2, 2035: 0.3}}}


def test_deep_set_types_a_mapping_values_year_keys_like_the_template() -> None:
    # A bundle is stored as JSON: a mapping value arrives with string keys.
    defaults = {"sector": {"share": {2020: 0, 2030: 0.1, 2050: 1}}}
    cfg: dict[Any, Any] = {}
    deep_set(cfg, "sector.share", {"2030": 0.2, "2040": 0.7}, like=defaults)

    assert cfg == {"sector": {"share": {2030: 0.2, 2040: 0.7}}}


def test_deep_set_keeps_a_mapping_values_digit_keys_without_int_keys_beside_them() -> (
    None
):
    cfg: dict[Any, Any] = {}
    deep_set(cfg, "run.names", {"2030": "x"}, like={"run": {"names": {"a": "b"}}})
    deep_set(cfg, "run.other", {"2030": "y"})

    assert cfg == {"run": {"names": {"2030": "x"}, "other": {"2030": "y"}}}


def test_deep_set_types_nested_mapping_values_level_by_level() -> None:
    defaults = {"sector": {"by_country": {"DE": {2030: 0.1}}}}
    cfg: dict[Any, Any] = {}
    deep_set(
        cfg,
        "sector",
        {"by_country": {"DE": {"2030": 0.2}, "FR": {"2030": 0.3}}, "flag": [1]},
        like=defaults,
    )

    assert cfg == {
        "sector": {
            "by_country": {"DE": {2030: 0.2}, "FR": {"2030": 0.3}},
            "flag": [1],
        }
    }


def test_deep_set_keeps_a_digit_key_a_string_without_int_keys_beside_it() -> None:
    cfg: dict[Any, Any] = {}
    deep_set(cfg, "run.name.2030", "x", like={"run": {"name": "base"}})

    assert cfg == {"run": {"name": {"2030": "x"}}}


@pytest.mark.parametrize(
    "layers",
    [
        ({"a": {"b": 1, "c": 2}}, {"a": {"b": 3}}),
        ({"a": {"b": 1}}, {"a": 5}),
        ({"a": {"b": 1}}, {"a": 5}, {"a": {"c": 2}}),
        ({"a": 5}, {"a": {"b": 1}}),
        ({"a": {"b": 1}}, {"a": {"b": None}}),
        ({}, {"b": 1}),
    ],
)
def test_layered_get_reads_what_the_merge_holds(layers: tuple[dict, ...]) -> None:
    merged = functools.reduce(deep_merge, layers, {})

    for path in ("a.b", "a.c", "b"):
        assert layered_get(layers, path) == deep_get(merged, path)


@pytest.mark.parametrize(
    "text",
    [
        "a: &a {x: 1, y: 2}\nb: {<<: *a, y: 3}\n",
        "a: &a {x: 1}\nb: &b {x: 2, z: 3}\nc: {<<: [*a, *b], w: 4}\n",
        "a: &a {1: x, '1': y}\nb: {<<: *a, 1: z}\n",
        "a: 1\na: 2\n",
    ],
    ids=["override", "first-merge-wins", "int-and-string-keys", "duplicate-key"],
)
def test_load_yaml_reads_what_safe_load_reads(text: str) -> None:
    assert load_yaml(text) == yaml.safe_load(text)


def test_a_config_swapped_for_a_fifo_is_refused_without_blocking(
    tmp_path: Path,
) -> None:
    fifo = tmp_path / "config.yaml"
    os.mkfifo(fifo)

    with pytest.raises(FileNotFoundError):
        call_without_blocking(fifo, lambda: read_config_text(tmp_path, fifo.name))


def test_a_config_linked_out_of_the_project_is_refused(tmp_path: Path) -> None:
    (tmp_path / "secret.yaml").write_text("a: 1")
    root = tmp_path / "project"
    root.mkdir()
    (root / "config.yaml").symlink_to(tmp_path / "secret.yaml")

    with pytest.raises(FileNotFoundError, match="out of the project"):
        read_config_text(root, "config.yaml")


def test_a_config_linked_into_the_content_store_is_read(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    settings_module.install_overrides(store={"local_dir": str(store)})
    stock(Path(tier_root(str(store))), b"a: 1")
    [blob] = (p for p in store.rglob("*") if p.is_file())
    root = tmp_path / "project"
    root.mkdir()
    (root / "config.yaml").symlink_to(blob)

    assert read_config_text(root, "config.yaml") == "a: 1"
