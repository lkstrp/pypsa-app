"""The address of a figure, board or document.

`<kind>:<id>[#<section>[/<item>]]` for a board or figure, `<kind>:<id>[@<version>]`
for a document, `report:<id>#charts/<directive id>` for one chart of a report.
"""

from __future__ import annotations

import re
from typing import get_args

from pydantic import BaseModel

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.documents import DocumentKind

__all__ = ["DOCUMENT_KINDS", "Address"]

DOCUMENT_KINDS: tuple[str, ...] = get_args(DocumentKind.__value__)

# A kind or a section.
_WORD = re.compile(r"^[a-z][a-z-]{0,31}\Z")


class Address(BaseModel, frozen=True):
    """A surface (`<kind>:<id>`), optionally a section of it and an item in that.

    A document surface instead takes an optional version, or, for a report, one of
    its charts.
    """

    surface: str
    section: str | None = None
    item: str | None = None
    version: int | None = None

    @property
    def kind(self) -> str:
        """Return the word before the first colon of the surface."""
        return self.surface.partition(":")[0]

    @property
    def id(self) -> str:
        """Return the surface after its kind."""
        return self.surface.partition(":")[2]

    @classmethod
    def parse(cls, text: str) -> Address:
        """Parse an address, else `UnprocessableError`.

        An id may be a path holding `#`: what follows the last one is a section only
        when it is shaped like one, so `network:c#d.record` is a surface alone.
        """
        kind = text.partition(":")[0]
        if kind == "report" and "#" in text:
            return cls._parse_report_chart(text)
        if kind in DOCUMENT_KINDS:
            return cls._parse_document(text)
        surface, hash_, rest = text.rpartition("#")
        section, slash, item = rest.partition("/")
        if section and (not _WORD.match(section) or "/" in item):
            hash_ = ""
        if not hash_:
            surface = text
        kind, colon, ident = surface.partition(":")
        if not colon or not ident or not _WORD.match(kind):
            msg = f"Address {text!r} must start with '<kind>:<id>' (kind: a-z and '-')."
            raise UnprocessableError(msg)
        if not hash_:
            return cls(surface=surface)
        if not section or (slash and not item):
            msg = f"Address {text!r} must read '#<section>' or '#<section>/<item>'."
            raise UnprocessableError(msg)
        return cls(surface=surface, section=section, item=item if slash else None)

    @classmethod
    def _parse_report_chart(cls, text: str) -> Address:
        """Parse `report:<id>#charts/<directive id>`, which names no version."""
        surface, _, rest = text.partition("#")
        section, _, item = rest.partition("/")
        if (
            not surface.partition(":")[2]
            or section != "charts"
            or not item
            or any(c in item for c in "/#")
            or "@" in text
        ):
            msg = (
                f"Address {text!r} must read 'report:<id>#charts/<directive id>': "
                "'charts' is a report's only section and takes no '@<version>'."
            )
            raise UnprocessableError(msg)
        return cls(surface=surface, section=section, item=item)

    @classmethod
    def _parse_document(cls, text: str) -> Address:
        """Parse `<kind>:<id>[@<version>]`; `@` is the version only for documents."""
        if "#" in text:
            msg = f"Address {text!r} names a document, which has no sections."
            raise UnprocessableError(msg)
        surface, at, number = text.rpartition("@")
        if not at:
            surface = text
        if not surface.partition(":")[2]:
            msg = f"Address {text!r} must read '<kind>:<id>'."
            raise UnprocessableError(msg)
        if not at:
            return cls(surface=surface)
        if not number.isascii() or not number.isdecimal() or int(number) < 1:
            msg = f"Address {text!r} must end in '@<version>', a number from 1."
            raise UnprocessableError(msg)
        return cls(surface=surface, version=int(number))

    def __str__(self) -> str:
        out = self.surface
        if self.version is not None:
            return f"{out}@{self.version}"
        if self.section is not None:
            out += f"#{self.section}"
            if self.item is not None:
                out += f"/{self.item}"
        return out
