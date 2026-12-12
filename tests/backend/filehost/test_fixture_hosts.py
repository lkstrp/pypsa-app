"""The default allow-lists cover every host the committed library outputs load from.

Offline stand-in for the browser spec `e2e/tests/filehost-html-policy.spec.ts`: it
reads `e2e/fixtures/rich/*.html` and checks each loaded host against the `Settings`
defaults, with CSP host-source matching.
"""

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from pypsa_app.backend.settings import FILE_HOST_CODE_HOSTS, FILE_HOST_DATA_HOSTS

RICH = Path(__file__).parents[3] / "e2e" / "fixtures" / "rich"
FIXTURES = sorted(RICH.glob("*.html"))

# Hosts that only appear as links, attribution text or XML namespaces, never as a load.
NOT_LOADS = {
    "www.openstreetmap.org": "folium's attribution link to the OSM copyright page",
    "www.w3.org": "SVG and XHTML namespace URIs",
}

_URL = re.compile(r"https?://[^\s\"'<>()\\,]+")
_CODE_HOSTS = list(FILE_HOST_CODE_HOSTS)
_DATA_HOSTS = list(FILE_HOST_DATA_HOSTS)


class _Loads(HTMLParser):
    """Collect (kind, url): "code" is script/style/font, "data" is img/connect."""

    def __init__(self) -> None:
        super().__init__()
        self.loads: list[tuple[str, str]] = []
        self._inline: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "script" and a.get("src"):
            self.loads.append(("code", a["src"] or ""))
        elif tag == "link" and a.get("href"):
            self.loads.append(("code", a["href"] or ""))
        elif tag == "img" and a.get("src"):
            self.loads.append(("data", a["src"] or ""))
        if tag in {"script", "style"}:
            self._inline = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._inline:
            self._inline = None

    def handle_data(self, data: str) -> None:
        # URL strings in inline scripts are fetched at runtime (tiles, styles, geojson);
        # in inline styles they are @font-face and @import sources.
        if self._inline == "script":
            self.loads.extend(("data", u) for u in _URL.findall(data))
        elif self._inline == "style":
            self.loads.extend(("code", u) for u in _URL.findall(data))


def _host(url: str) -> str | None:
    if not url.startswith(("http://", "https://")):
        return None
    # Tile templates use {s} for a subdomain letter.
    return (urlsplit(url.replace("{s}", "a")).hostname or "").lower() or None


def _covers(source: str, host: str) -> bool:
    if source.startswith("*."):
        return host.endswith(source[1:]) and host != source[2:]
    return host == source


def _loaded_hosts(path: Path) -> list[tuple[str, str]]:
    parser = _Loads()
    parser.feed(path.read_text())
    seen: dict[tuple[str, str], None] = {}
    for kind, url in parser.loads:
        host = _host(url)
        if host and host not in NOT_LOADS:
            seen[(kind, host)] = None
    return list(seen)


def test_covers_matches_subdomains_only() -> None:
    assert _covers("*.example.org", "a.example.org")
    assert not _covers("*.example.org", "example.org")
    assert not _covers("*.example.org", "evilexample.org")
    assert _covers("example.org", "example.org")


def test_fixtures_present() -> None:
    names = {p.stem for p in FIXTURES}
    assert names == {
        "folium_map",
        "pydeck_map",
        "plotly_maplibre",
        "plotly_geo",
        "plotly_scattergl",
        "bokeh_customjs",
    }


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_hosts_are_allowed_by_default(path: Path) -> None:
    loads = _loaded_hosts(path)
    assert loads
    missing = [
        f"{kind}:{host}"
        for kind, host in loads
        if not any(
            _covers(s, host) for s in (_CODE_HOSTS if kind == "code" else _DATA_HOSTS)
        )
    ]
    assert not missing, f"{path.name} loads from hosts the defaults lack: {missing}"
