"""The page the app hands to the browser in place of its link."""

from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit


def link_in(page_url: str) -> str:
    """Return the link that the page at a file URL leads to."""
    text = Path(unquote(urlsplit(page_url).path)).read_text()
    found = re.search(r'content="0; url=([^"]+)"', text)
    assert found is not None
    return html.unescape(found[1])
