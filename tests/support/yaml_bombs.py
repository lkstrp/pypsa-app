"""Small texts that cost a parser or a later walk far more than their size.

The expanding ones write out to over 300,000 nodes, the largest budget in use.
"""

from typing import Any


def _alias() -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]" for i in range(1, 9)]
    return "\n".join(lines) + "\n"


def _wide_alias() -> str:
    return f"a: &a [{'x,' * 1000}]\nb: [{'*a,' * 340_000}]\n"


def _merge() -> str:
    lines = ["m0: &m0 {k: 0}"]
    lines += [f"m{i}: &m{i} {{<<: [*m{i - 1}, *m{i - 1}]}}" for i in range(1, 31)]
    return "\n".join(lines) + "\n"


def _merge_product() -> str:
    keys = ", ".join(f"k{i}: 0" for i in range(1000))
    merges = "".join("- {<<: *base}\n" for _ in range(1000))
    return f"base: &base {{{keys}}}\nmerged:\n{merges}"


YAML_BOMBS: dict[str, str] = {
    "alias": _alias(),
    "wide-alias": _wide_alias(),
    "merge": _merge(),
    "merge-product": _merge_product(),
    "self-reference": "a: &a {b: *a}\n",
    "base-60": "a: 1" + ":1" * 100_000 + "\n",
    "depth": "a: " + "[" * 500 + "]" * 500 + "\n",
}


def schema_bomb() -> dict[str, Any]:
    """A JSON schema of 30 `anyOf` levels with two refs to the next one."""
    defs: dict[str, Any] = {
        f"level{i}": {
            "anyOf": [{"$ref": f"#/$defs/level{i + 1}"} for _ in range(2)],
        }
        for i in range(30)
    }
    defs["level30"] = {"type": "string"}
    return {
        "type": "object",
        "properties": {"key": {"$ref": "#/$defs/level0"}},
        "$defs": defs,
    }
