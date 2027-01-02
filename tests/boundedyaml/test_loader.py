import io
import time
from pathlib import Path

import pytest
import yaml

from boundedyaml import (
    MAX_YAML_BYTES,
    MAX_YAML_DEPTH,
    MAX_YAML_NODES,
    YamlBudgetError,
    load_yaml,
    read_bounded,
)
from tests.support.yaml_bombs import YAML_BOMBS

STOCK_CONFIG = (
    Path(__file__).resolve().parents[2]
    / "workflows/pypsa-eur/config/config.default.yaml"
)


@pytest.mark.parametrize("text", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
def test_refuses_each_bomb(text: str) -> None:
    with pytest.raises(YamlBudgetError):
        load_yaml(text)


@pytest.mark.parametrize("text", YAML_BOMBS.values(), ids=YAML_BOMBS.keys())
def test_refuses_each_bomb_quickly(text: str) -> None:
    spent = []
    for _ in range(3):
        start = time.process_time()
        with pytest.raises(YamlBudgetError):
            load_yaml(text)
        spent.append(time.process_time() - start)
    assert min(spent) < 0.1


@pytest.mark.parametrize(
    "text",
    [
        "a: &a [1, 2]\nb: *a\nc: [*a, *a]\n",
        "base: &b {x: 1, y: 2}\nuse: {<<: *b, y: 3}\nmore: {<<: [*b, {z: 4}]}\n",
        "2030: {2040: 1.5}\n",
        "day: 2013-03-01\nat: 2013-03-01 12:30:00\nsexagesimal: 1:30\n",
        "text: 'a' \nflag: yes\nnothing: ~\n",
        "a: &a {x: 1}\nb: &b {x: 2, z: 3}\nc: {<<: [*a, *b], w: 4}\n",
        "a: &a {1: x, '1': y}\nb: {<<: *a, 1: z}\n",
        "a: 1\na: 2\n",
        "",
        "# only a comment\n",
        "\ufeffa: 1\n",
    ],
    ids=[
        "alias",
        "merge",
        "year-keys",
        "dates",
        "scalars",
        "first-merge-wins",
        "int-and-string-keys",
        "duplicate-key",
        "empty",
        "comment",
        "bom",
    ],
)
def test_loads_as_safe_load_does(text: str) -> None:
    assert load_yaml(text) == yaml.safe_load(text)
    assert load_yaml(text.encode()) == yaml.safe_load(text)


@pytest.mark.parametrize(
    "text",
    [
        "a: 2013-02-30",
        "a: !!bool x",
        "a: !!int ''",
        "a: !!float ''",
        "a: !!timestamp x",
        "a: !!python/name:os.system ''",
        "a: *missing",
        "? [1]\n: 2",
        "a: 1\n---\nb: 2\n",
        "a: [",
        "a: \udcff",
        b"a: \xff",
    ],
    ids=[
        "date",
        "bool",
        "empty-int",
        "empty-float",
        "timestamp",
        "python-tag",
        "undefined-alias",
        "list-key",
        "two-documents",
        "syntax",
        "surrogate",
        "bytes",
    ],
)
def test_broken_text_raises_a_yaml_error(text: str | bytes) -> None:
    with pytest.raises(yaml.YAMLError):
        load_yaml(text)


def test_refuses_one_byte_over_the_limit() -> None:
    text = "a: 1\n#" + "x" * (MAX_YAML_BYTES - 6)
    assert load_yaml(text) == {"a": 1}
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml(text + "x")


def test_counts_bytes_not_characters() -> None:
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml("é: 1", max_bytes=4)


def test_node_limit_counts_each_alias_written_out() -> None:
    # The mapping, two keys, the list of three nodes and its alias: 9 nodes.
    text = "a: &a [1, 2]\nb: *a\n"
    assert load_yaml(text, max_nodes=9) == {"a": [1, 2], "b": [1, 2]}
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml(text, max_nodes=8)


def test_a_long_scalar_counts_by_its_length() -> None:
    assert load_yaml("x" * 19, max_nodes=2) == "x" * 19
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml("x" * 20, max_nodes=2)


def test_a_tag_prefix_counts_on_every_node_that_uses_it() -> None:
    text = f"%TAG !e! tag:{'x' * 1000}\n---\n" + "- !e!a b\n" * 20
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml(text, max_nodes=1000)


def _tagged(directives: int) -> str:
    lines = "".join(f"%TAG !t{i}! tag:x{i}\n" for i in range(directives))
    return f"{lines}---\na: 1\n"


def test_tag_directive_limit() -> None:
    assert load_yaml(_tagged(100)) == {"a": 1}
    for text in (_tagged(101), _tagged(101).encode()):
        with pytest.raises(YamlBudgetError, match="%TAG"):
            load_yaml(text)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_reads_bytes_as_utf_8_only(encoding: str) -> None:
    with pytest.raises(yaml.YAMLError):
        load_yaml(_tagged(101).encode(encoding))


def test_refuses_a_long_flat_list() -> None:
    with pytest.raises(YamlBudgetError, match="too large"):
        load_yaml("[" + "1," * MAX_YAML_NODES + "]")


def _nested(levels: int) -> str:
    return "[" * levels + "1" + "]" * levels


def test_depth_limit() -> None:
    load_yaml(_nested(MAX_YAML_DEPTH))
    with pytest.raises(YamlBudgetError, match="deep"):
        load_yaml(_nested(MAX_YAML_DEPTH + 1))


def test_depth_limit_holds_through_aliases() -> None:
    half = MAX_YAML_DEPTH // 2
    text = f"a: &a {_nested(half)}\nb: {'[' * half}*a{']' * half}\n"
    with pytest.raises(YamlBudgetError, match="deep"):
        load_yaml(text)


@pytest.mark.parametrize(
    "text",
    ["1" * 101, "1." + "1" * 99, "!!int '" + "1" * 101 + "'"],
    ids=["int", "float", "explicit-tag"],
)
def test_refuses_a_long_number(text: str) -> None:
    with pytest.raises(YamlBudgetError):
        load_yaml(text)


@pytest.mark.parametrize("tag", ["!!int", "!!float"])
def test_refuses_a_collection_tagged_as_a_number(tag: str) -> None:
    with pytest.raises(YamlBudgetError, match="tagged as a number"):
        load_yaml(f"a: {tag} {{=: '{'1' * 101}'}}")


def test_takes_a_number_at_the_limit() -> None:
    assert load_yaml("1" * 100) == int("1" * 100)
    assert load_yaml("'" + "1" * 101 + "'") == "1" * 101


def test_number_key_limit() -> None:
    assert load_yaml("1" * 18 + ": a") == {int("1" * 18): "a"}
    assert load_yaml("'" + "1" * 19 + "': a") == {"1" * 19: "a"}
    with pytest.raises(YamlBudgetError, match="mapping key"):
        load_yaml("1" * 19 + ": a")


def test_read_bounded_takes_the_limit_and_refuses_more() -> None:
    assert read_bounded(io.BytesIO(b"abcd"), 4) == b"abcd"
    handle = io.BytesIO(b"abcdefgh")
    with pytest.raises(YamlBudgetError, match="too large"):
        read_bounded(handle, 4)
    assert handle.tell() == 5


def test_read_bounded_joins_short_reads() -> None:
    class Dribble(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            return super().read(1)

    assert read_bounded(Dribble(b"abcd"), 4) == b"abcd"
    with pytest.raises(YamlBudgetError):
        read_bounded(Dribble(b"abcde"), 4)


@pytest.mark.fork
def test_stock_config_loads_as_safe_load_does() -> None:
    if not STOCK_CONFIG.exists():
        pytest.skip("no fork checkout; run make deps")
    text = STOCK_CONFIG.read_text()
    assert load_yaml(text) == yaml.safe_load(text)
