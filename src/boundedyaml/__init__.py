"""One bounded YAML loader for text that a project, a run or a cluster account writes.

Aliases and merge keys let a few bytes stand for a huge document. The limits hold
while the document is composed, before anything is built from it.
"""

from typing import Any, BinaryIO

import yaml
from yaml.composer import Composer
from yaml.constructor import SafeConstructor
from yaml.cyaml import CParser
from yaml.resolver import Resolver

__all__ = [
    "MAX_YAML_BYTES",
    "MAX_YAML_DEPTH",
    "MAX_YAML_NODES",
    "YamlBudgetError",
    "load_yaml",
    "read_bounded",
]

MAX_YAML_BYTES = 1024 * 1024
MAX_YAML_NODES = 100_000
MAX_YAML_DEPTH = 50
# Base-60 and plain integers convert in quadratic time.
_MAX_NUMBER_CHARS = 100
# Longer integers can share one hash, which makes building a dict quadratic.
_MAX_NUMBER_KEY_CHARS = 18
# libyaml compares each `%TAG` directive with all before it, ahead of any node.
_MAX_TAG_DIRECTIVES = 100
_NUMBER_TAGS = frozenset({"tag:yaml.org,2002:int", "tag:yaml.org,2002:float"})


class YamlBudgetError(yaml.YAMLError):
    """YAML text that costs more to load than the limits allow."""


def _too_many_bytes(max_bytes: int) -> YamlBudgetError:
    return YamlBudgetError(f"the YAML is too large: more than {max_bytes} bytes")


def _too_deep() -> YamlBudgetError:
    return YamlBudgetError(
        f"the YAML is nested deeper than {MAX_YAML_DEPTH} collections"
    )


# Composer comes first, so nodes are composed in Python and libyaml only parses.
class _Loader(Composer, CParser, SafeConstructor, Resolver):
    def __init__(self, stream: str, max_nodes: int) -> None:
        Composer.__init__(self)
        CParser.__init__(self, stream)
        SafeConstructor.__init__(self)
        Resolver.__init__(self)
        self._max_nodes = max_nodes
        self._composed = 0
        self._open = 0
        # Per composed node: its size and height with every alias written out.
        self._extents: dict[int, tuple[int, int]] = {}

    def _too_many_nodes(self) -> YamlBudgetError:
        return YamlBudgetError(
            f"the YAML is too large: more than {self._max_nodes} nodes "
            "with every alias written out"
        )

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            node = super().compose_node(parent, index)
            if id(node) not in self._extents:
                msg = "a YAML alias refers to a node that holds it"
                raise YamlBudgetError(msg)
            self._composed += self._extents[id(node)][0]
            if self._composed > self._max_nodes:
                raise self._too_many_nodes()
            return node

        # A `%TAG` prefix is written out on every node that uses it.
        self._composed += 1 + len(self.peek_event().tag or "") // 10
        if self._composed > self._max_nodes:
            raise self._too_many_nodes()
        collection = not self.check_event(yaml.ScalarEvent)
        # Checked on the way in too, as composing recurses.
        self._open += collection
        if self._open > MAX_YAML_DEPTH:
            raise _too_deep()
        node = super().compose_node(parent, index)
        self._open -= collection
        self._extents[id(node)] = self._extent(node)
        return node

    def _extent(self, node: yaml.Node) -> tuple[int, int]:
        if isinstance(node, yaml.ScalarNode):
            if node.tag in _NUMBER_TAGS and len(node.value) > _MAX_NUMBER_CHARS:
                msg = f"a YAML number is longer than {_MAX_NUMBER_CHARS} characters"
                raise YamlBudgetError(msg)
            size, height = 1 + len(node.value) // 10, 0
        else:
            # PyYAML reads a tagged `{=: value}` mapping as that scalar.
            if node.tag in _NUMBER_TAGS:
                msg = "a YAML collection is tagged as a number"
                raise YamlBudgetError(msg)
            children = node.value
            if isinstance(node, yaml.MappingNode):
                if any(
                    key.tag in _NUMBER_TAGS and len(key.value) > _MAX_NUMBER_KEY_CHARS
                    for key, _ in children
                ):
                    msg = (
                        "a YAML mapping key is a number longer than "
                        f"{_MAX_NUMBER_KEY_CHARS} characters"
                    )
                    raise YamlBudgetError(msg)
                children = [part for pair in children for part in pair]
            extents = [self._extents[id(child)] for child in children]
            size = 1 + sum(size for size, _ in extents)
            height = 1 + max((height for _, height in extents), default=0)
        if size > self._max_nodes:
            raise self._too_many_nodes()
        # An alias can stack subtrees deeper than the text nests.
        if height > MAX_YAML_DEPTH:
            raise _too_deep()
        return size, height


def load_yaml(
    text: str | bytes,
    *,
    max_bytes: int = MAX_YAML_BYTES,
    max_nodes: int = MAX_YAML_NODES,
) -> Any:
    """Parse one YAML document as `yaml.safe_load` does, within the limits.

    Raises `yaml.YAMLError` for any refusal, `YamlBudgetError` for a limit.
    """
    try:
        # A character is at least a byte, so a long str is never encoded.
        if len(text) > max_bytes or (
            isinstance(text, str) and len(text.encode()) > max_bytes
        ):
            raise _too_many_bytes(max_bytes)
        # libyaml would also take UTF-16, which hides a directive from the count.
        if isinstance(text, bytes):
            text = text.decode()
        if text.count("%TAG") > _MAX_TAG_DIRECTIVES:
            msg = f"the YAML has more than {_MAX_TAG_DIRECTIVES} %TAG directives"
            raise YamlBudgetError(msg)
        return _Loader(text, max_nodes).get_single_data()
    except (
        ArithmeticError,
        AttributeError,
        LookupError,
        RecursionError,
        TypeError,
        ValueError,
    ) as err:
        # PyYAML's constructors let these through for a value its tag cannot take.
        msg = f"the YAML holds an invalid value ({type(err).__name__})"
        raise yaml.YAMLError(msg) from err


def read_bounded(handle: BinaryIO, max_bytes: int = MAX_YAML_BYTES) -> bytes:
    """Read a whole file of at most `max_bytes`, never more than one byte past it."""
    data = bytearray()
    while len(data) <= max_bytes:
        chunk = handle.read(max_bytes + 1 - len(data))
        if not chunk:
            return bytes(data)
        data += chunk
    raise _too_many_bytes(max_bytes)
