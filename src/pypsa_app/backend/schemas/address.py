"""The address of a figure or board: `<kind>:<id>[#<section>[/<item>]]`."""

from __future__ import annotations

import re

from pydantic import BaseModel

from pypsa_app.backend.errors import UnprocessableError

__all__ = ["Address"]

_KIND = re.compile(r"^[a-z][a-z-]{0,31}\Z")


class Address(BaseModel, frozen=True):
    """A surface (`<kind>:<id>`), optionally a section of it and an item in that."""

    surface: str
    section: str | None = None
    item: str | None = None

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
        """Parse `<kind>:<id>[#<section>[/<item>]]`, else `UnprocessableError`."""
        surface, hash_, rest = text.rpartition("#")
        if not hash_:
            surface, rest = text, ""
        kind, colon, ident = surface.partition(":")
        if not colon or not ident or not _KIND.match(kind):
            msg = f"Address {text!r} must start with '<kind>:<id>' (kind: a-z and '-')."
            raise UnprocessableError(msg)
        if not hash_:
            return cls(surface=surface)
        section, slash, item = rest.partition("/")
        if not section or (slash and not item):
            msg = f"Address {text!r} must read '#<section>' or '#<section>/<item>'."
            raise UnprocessableError(msg)
        return cls(surface=surface, section=section, item=item if slash else None)

    def __str__(self) -> str:
        out = self.surface
        if self.section is not None:
            out += f"#{self.section}"
            if self.item is not None:
                out += f"/{self.item}"
        return out
