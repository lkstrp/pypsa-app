"""The pure fold: change-set validation, layer application, leaf diff, YAML."""

from __future__ import annotations

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.configs.fold import (
    apply_layer,
    leaf_diff,
    render_yaml,
    validate_change,
)
from pypsa_app.backend.workflows.config import deep_delete
from tests.support.configs import set_change, unset_change


def test_set_overrides_a_nested_leaf_without_touching_the_base() -> None:
    base = {"solving": {"solver": {"name": "gurobi", "threads": 4}}}
    out = apply_layer(base, [set_change("solving.solver.name", "glpk")])
    assert out == {"solving": {"solver": {"name": "glpk", "threads": 4}}}
    assert base["solving"]["solver"]["name"] == "gurobi"


def test_unset_restores_the_base_value() -> None:
    base = {"a": {"b": 1}}
    out = apply_layer(base, [set_change("a.b", 2), unset_change("a.b")])
    assert out == {"a": {"b": 1}}


def test_unset_of_a_key_the_base_lacks_removes_it() -> None:
    base = {"a": {"b": 1}}
    out = apply_layer(base, [set_change("a.c", 3), unset_change("a.c")])
    assert out == {"a": {"b": 1}}


def test_list_value_replaces_whole() -> None:
    out = apply_layer({"countries": ["DE", "FR"]}, [set_change("countries", ["BE"])])
    assert out == {"countries": ["BE"]}


def test_year_segments_become_int_keys_like_the_base() -> None:
    base = {"costs": {2030: {"x": 1}}}
    out = apply_layer(base, [set_change("costs.2040.x", 2)])
    assert out == {"costs": {2030: {"x": 1}, 2040: {"x": 2}}}


def test_entries_apply_in_order() -> None:
    out = apply_layer({}, [set_change("a", 1), set_change("a", 2)])
    assert out == {"a": 2}
    out = apply_layer({}, [set_change("a.b", 1), set_change("a", 5)])
    assert out == {"a": 5}


def test_leaf_diff_reports_changed_and_new_leaves() -> None:
    base = {"a": {"b": 1, "c": 2}, "l": [1]}
    resolved = {"a": {"b": 1, "c": 3, "d": 4}, "l": [1, 2]}
    diff = {d.path: d for d in leaf_diff(resolved, base)}
    assert set(diff) == {"a.c", "a.d", "l"}
    assert (diff["a.c"].default, diff["a.c"].current) == (2, 3)
    assert (diff["a.d"].default, diff["a.d"].current) == (None, 4)


def test_render_yaml_keeps_key_order() -> None:
    assert render_yaml({"z": 1, "a": {"y": 2}}) == "z: 1\na:\n  y: 2\n"


def test_deep_delete_removes_a_leaf_and_ignores_absent_paths() -> None:
    mapping = {"a": {"b": 1, 2030: {"c": 2}}}
    deep_delete(mapping, "a.b")
    deep_delete(mapping, "a.2030.c")
    deep_delete(mapping, "x.y")
    assert mapping == {"a": {2030: {}}}


@pytest.mark.parametrize(
    ("path", "op", "value"),
    [
        ("", "set", 1),
        ("a..b", "set", 1),
        ("a." + "x" * 201, "set", 1),
        ("a", "delete", None),
        ("a", "set", object()),
        ("a", "set", float("nan")),
        ("a", "set", {"k": [float("inf")]}),
        ("a", "set", "x" * 70_000),
    ],
)
def test_validate_change_refuses(path: str, op: str, value: object) -> None:
    with pytest.raises(UnprocessableError):
        validate_change(path, op, value)


def test_validate_change_accepts_good_entries() -> None:
    validate_change("a.b.2030", "set", {"k": [1, 2]})
    validate_change("a.b", "unset", None)


def test_a_change_types_its_keys_against_the_template_over_an_empty_base() -> None:
    out = apply_layer({}, [set_change("a.2030", 2)], like={"a": {2030: 1}})
    assert out == {"a": {2030: 2}}
