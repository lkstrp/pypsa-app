"""The workflow code of one checkout, read once and searched in memory."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import cache, cached_property
from itertools import islice
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.schemas.study import Verdict

_HIT_CAP = 25
# Each entry of a map is looked up below every name the map is assigned to.
_ALIAS_CAP = 100
# Characters of workflow code one check holds, about twice a real workflow's. The
# indexes over it can take many times its size.
MAX_CODE_SIZE = 5_000_000
_WORD = re.compile(r"\w+")
# A quote with the string behind it captured. The string is not consumed, as a
# quote that closes one string can open the next.
STRING = r"""['"](?=([^'"\n]*+)['"]"""
QUOTED = re.compile(STRING + ")")
# What opens and ends the header of a loop or comprehension.
_LOOP_WORD = re.compile(r"(?P<for>\bfor\s)|(?P<in>(?<=\s)in\s)|[:\n]")

# What may close the read of a name, matched right behind it. Possessive, so a
# literal subscript behind the name is never skipped.
_READ = r"""['"]?+(?:,[^()\n]{0,200}+\))?+\]?+\)?+"""
_LOOKUP = re.compile(
    _READ + r"(?:\.(?:items|keys|values)\(|\[[A-Za-z_]|\.get\([A-Za-z_])"
)
_WHOLE_READ = re.compile(_READ + r"(?!\s*[\[.])")
_LINE_END = re.compile(_READ + r",?[ \t]*(?:#.*)?$", re.MULTILINE)
# The end of a read of a name itself, without a call around it.
_READ_END = r"""(?:['"](?:\]|(?:,[^()\n]{0,200}+)?+\)))?+"""
# Neither read further nor assigned to.
_PASSED_ON = re.compile(_READ_END + r"(?!\s*+(?:[\[.]|=(?!=)))")
_ASSIGNED = re.compile(_READ_END + r",?[ \t]*+(?:#.*)?$", re.MULTILINE)
# A value that opens with a quote is a constant, not a read.
_ASSIGNMENT = re.compile(r"""[ \t]*(\w+)[ \t]*=(?![ \t]*+['"])[^=\n]*""")


class Read(NamedTuple):
    """A way of reading names: the captures of `how` that equal `names`.

    With `assigned`, a name that code assigns a read of the first one to counts
    for it.
    """

    how: re.Pattern[str]
    names: tuple[str, ...]
    assigned: bool = False


class EntriesRead(NamedTuple):
    """A read of the entries of the map `name` as data, by a loop or a variable."""

    name: str


# No tuple, which would equal an `EntriesRead` of the same name as a cache key.
@dataclass(frozen=True)
class PassedOn:
    """A read of the map `name` as a whole, such as an argument of a call.

    Assigning the map to a name is none, but passing on that name is.
    """

    name: str


type Search = str | Read | EntriesRead | PassedOn


def is_workflow_code(path: str) -> bool:
    """Whether a model-relative path is workflow code, which may read a config key."""
    file = PurePosixPath(path)
    return path == "Snakefile" or (
        file.parts[0] in ("scripts", "rules")
        and (file.suffix in (".py", ".smk") or file.name == "Snakefile")
    )


def refuse_oversized(verdict: Verdict) -> None:
    """Fail a check of more workflow code than it may hold."""
    verdict.fail(
        "workflow-too-large",
        "the workflow code in scripts/ and rules/ is too large to check",
    )


def _loop_sources(source: str) -> list[tuple[int, int]]:
    """Return the spans behind the `in` of each `for`, up to the colon or line end.

    A single pass, as no pattern finds them in linear time.
    """
    spans = []
    looping, start = False, None
    for match in _LOOP_WORD.finditer(source):
        if match["for"]:
            looping = True
        elif match["in"]:
            if looping and start is None:
                start = match.end()
        else:
            if start is not None:
                spans.append((start, match.start()))
            looping, start = False, None
    if start is not None:
        spans.append((start, len(source)))
    return spans


class SourceText:
    """The text of one file, indexed once so that a name costs only its occurrences.

    The text is written in the project's VM and `re` holds the GIL, so no name may
    cost a pass over it.
    """

    def __init__(self, text: str) -> None:
        """Index nothing until the first name is asked for."""
        self._text = text
        self.reads_entries = cache(self._reads_entries)
        self._looks_up = cache(self._uses_as_data)

    @cached_property
    def _words(self) -> dict[str, list[int]]:
        words: dict[str, list[int]] = {}
        for match in _WORD.finditer(self._text):
            words.setdefault(match[0], []).append(match.start())
        return words

    @cached_property
    def _strings(self) -> dict[str, list[int]]:
        strings: dict[str, list[int]] = {}
        for match in QUOTED.finditer(self._text):
            strings.setdefault(match[1], []).append(match.start(1))
        return strings

    @cached_property
    def _loops(self) -> list[tuple[int, int]]:
        return _loop_sources(self._text)

    def _starts(self, token: str) -> list[int]:
        """Return where `token` stands as a whole word.

        One with a symbol (`heat500+`) is no word, code reads it as a string.
        """
        index = self._words if _WORD.fullmatch(token) else self._strings
        return index.get(token, []) if token else []

    def count(self, token: str) -> int:
        """Return how often `token` stands in the text."""
        return len(self._starts(token))

    def quotes(self, key: str) -> bool:
        """Whether the text holds `key` whole as a string."""
        return key in self._strings

    def _reads_entries(self, block: str) -> bool:
        """Whether the text loops over `block` or looks an entry up by a variable.

        Its entries are data then, which code never spells out. A name the block is
        assigned to counts for it.
        """
        return any(map(self._looks_up, {block, *self.aliases(block)}))

    def aliases(self, block: str) -> Iterator[str]:
        """Yield each name a line ending in a read of `block` assigns it to."""
        return (name for _, name in self._assignments(block))

    def passes_on(self, name: str, *, alias: bool) -> bool:
        """Whether the text reads `name` as a whole.

        Assigning it to another name counts for an `alias` only, as the names an
        alias is assigned to are not followed.
        """
        text = self._text
        assigned = set() if alias else {at for at, _ in self._assignments(name)}
        return any(
            _PASSED_ON.match(text, at + len(name))
            and not (at in assigned and _ASSIGNED.match(text, at + len(name)))
            for at in self._starts(name)
        )

    def _assignments(self, block: str) -> Iterator[tuple[int, str]]:
        """Yield where such a line reads `block`, with the name it assigns."""
        done = 0
        for at in self._starts(block):
            if at < done or not (end := _LINE_END.match(self._text, at + len(block))):
                continue
            done = end.end()
            line = self._text.rfind("\n", 0, at) + 1
            head = _ASSIGNMENT.match(self._text, line)
            if head and head.end() >= at:
                yield at, head[1]

    def _uses_as_data(self, name: str) -> bool:
        for at in self._starts(name):
            end = at + len(name)
            if _LOOKUP.match(self._text, end):
                return True
            if _WHOLE_READ.match(self._text, end):
                loop = bisect_right(self._loops, (at, len(self._text))) - 1
                if loop >= 0 and at < self._loops[loop][1]:
                    return True
        return False


class WorkflowCode:
    """The workflow code files under a model root, as they were when built."""

    def __init__(self, model_root: Path) -> None:
        """Read each workflow code file, skipping one that cannot be read.

        `oversized` says that they hold more than `MAX_CODE_SIZE` and the rest is
        left out, so the caller refuses the check.
        """
        self.oversized = False
        left = MAX_CODE_SIZE
        files = [model_root / "Snakefile"]
        for sub in ("scripts", "rules"):
            files.extend((model_root / sub).rglob("*"))
        self._texts: dict[str, str] = {}
        for file in files:
            path = file.relative_to(model_root).as_posix()
            if not (is_workflow_code(path) and file.is_file()):
                continue
            try:
                with file.open(errors="ignore") as source:
                    text = source.read(left + 1)
            except OSError:
                continue
            left -= len(text)
            if left < 0:
                self.oversized = True
                break
            self._texts[path] = text
        self.source = cache(self._source)
        self._aliases = cache(self._find_aliases)
        self._hits: dict[Search, list[str]] = {}
        self._reads: dict[re.Pattern[str], dict[tuple[str, ...], dict[str, None]]] = {}

    @cached_property
    def _index(self) -> dict[str, set[str]]:
        index: dict[str, set[str]] = {}
        for path, text in self._texts.items():
            for word in set(_WORD.findall(text)):
                index.setdefault(word, set()).add(path)
        return index

    def _source(self, path: str) -> SourceText | None:
        """Return the indexed text of a workflow code file, None when it is none."""
        text = self._texts.get(path)
        return None if text is None else SourceText(text)

    def _find_aliases(self, name: str) -> list[str]:
        """Return the names that code assigns a read of `name` to."""
        sources = filter(None, map(self.source, self._search(name)))
        found = dict.fromkeys(alias for s in sources for alias in s.aliases(name))
        return list(islice(found, _ALIAS_CAP))

    def _read_index(
        self, how: re.Pattern[str]
    ) -> dict[tuple[str, ...], dict[str, None]]:
        """Return the files by the names each match of `how` captures."""
        if how not in self._reads:
            index: dict[tuple[str, ...], dict[str, None]] = {}
            for path, text in self._texts.items():
                for match in how.finditer(text):
                    names = tuple(name for name in match.groups() if name is not None)
                    index.setdefault(names, {})[path] = None
            self._reads[how] = index
        return self._reads[how]

    def readers(self, token: Search) -> list[str]:
        """Model-relative paths of files holding `token` or the read.

        A token counts as a whole word, one with a symbol (`heat500+`) as a string.
        """
        if token not in self._hits:
            self._hits[token] = list(islice(self._search(token), _HIT_CAP))
        return list(self._hits[token])

    def _search(self, token: Search) -> Iterator[str]:
        if isinstance(token, EntriesRead):
            return (
                path
                for path in self._search(token.name)
                if (source := self.source(path)) and source.reads_entries(token.name)
            )
        if isinstance(token, PassedOn):
            return (
                path
                for name in dict.fromkeys([token.name, *self._aliases(token.name)])
                for path in self._search(name)
                if (source := self.source(path))
                and source.passes_on(name, alias=name != token.name)
            )
        if isinstance(token, Read):
            index = self._read_index(token.how)
            first, *rest = token.names
            firsts = [first, *(self._aliases(first) if token.assigned else ())]
            return iter({p: None for f in firsts for p in index.get((f, *rest), ())})
        if not _WORD.fullmatch(token):
            return iter(self._read_index(QUOTED).get((token,), ()))
        held = self._index.get(token, set())
        return (path for path in self._texts if path in held)
