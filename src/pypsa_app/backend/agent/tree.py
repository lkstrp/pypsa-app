"""Loader for the instruction tree, the markdown source of every instruction.

`TREE` is the packaged tree, loaded eagerly so a malformed tree fails at import.
A file that breaks a rule raises `TreeError` naming the file and the rule.

Layout under the root: `families/<id>.md` with an
optional `<id>.off.md` and `fragments/<name>.md`.
"""

import string
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from pypsa_app.backend.errors import TreeError

CONTEXT_ROOT = Path(__file__).parent / "context"


@dataclass(frozen=True)
class Tree:
    """The whole parsed and validated instruction tree."""

    families: Mapping[str, str]
    family_offs: Mapping[str, str]
    fragments: Mapping[str, str]

    @property
    def family_ids(self) -> frozenset[str]:
        """The id of every family with a text."""
        return frozenset(self.families)

    @property
    def fragment_names(self) -> frozenset[str]:
        """The name of every fragment."""
        return frozenset(self.fragments)

    def family(self, id: str) -> str:  # noqa: A002 - the id is the name's whole meaning
        """Return the family's text. Raises `TreeError` for an unknown id."""
        text = self.families.get(id)
        if text is None:
            msg = f"no family named {id!r}"
            raise TreeError(msg)
        return text

    def family_off(self, id: str) -> str | None:  # noqa: A002 - see `family`
        """Return the family's off text, or `None` when it has none."""
        return self.family_offs.get(id)

    def render(self, fragment: str, **values: str) -> str:
        """`fragment`'s text with `$placeholder` values substituted.

        Raises `TreeError` for an unknown fragment name or a value missing
        for one of the fragment's placeholders.
        """
        text = self.fragments.get(fragment)
        if text is None:
            msg = f"no fragment named {fragment!r}"
            raise TreeError(msg)
        try:
            return string.Template(text).substitute(**values)
        except KeyError as exc:
            msg = f"fragment {fragment!r} is missing a value for {exc}"
            raise TreeError(msg) from exc


def _load_fragments(fragments_dir: Path) -> dict[str, str]:
    """Load every `fragments/*.md`, stripped, each a valid `string.Template`.

    Stripping lets a fragment compose into a sentence without its file's own
    trailing newline. A stray `$` raises `TreeError` naming the file.
    """
    found: dict[str, str] = {}
    if fragments_dir.is_dir():
        for path in sorted(fragments_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8").strip()
            if not string.Template(text).is_valid():
                msg = f"{path}: fragment is not a valid template (a stray '$'?)"
                raise TreeError(msg)
            found[path.stem] = text
    return found


def _load_families(families_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Load `families/<id>.md` texts and their optional `<id>.off.md` texts.

    An off file without its family text raises `TreeError`. A missing
    directory is an empty mapping.
    """
    families: dict[str, str] = {}
    offs: dict[str, str] = {}
    if not families_dir.is_dir():
        return families, offs
    for path in sorted(families_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8").strip()
        if path.name.endswith(".off.md"):
            offs[path.name.removesuffix(".off.md")] = text
        else:
            families[path.stem] = text
    for family_id in sorted(set(offs) - set(families)):
        msg = f"{families_dir / f'{family_id}.off.md'}: off text without {family_id}.md"
        raise TreeError(msg)
    return families, offs


def load_tree(root: Path) -> Tree:
    """Parse and validate the instruction tree rooted at `root`.

    Raises `TreeError` on the first rule the tree breaks.
    """
    families, family_offs = _load_families(root / "families")

    return Tree(
        families=MappingProxyType(families),
        family_offs=MappingProxyType(family_offs),
        fragments=MappingProxyType(_load_fragments(root / "fragments")),
    )


TREE: Tree = load_tree(CONTEXT_ROOT)
