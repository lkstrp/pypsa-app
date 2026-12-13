"""Regenerate `rich/*.html`, the library outputs the file-host HTML policy test serves.

Run with:
    uv run --with folium --with pydeck --with plotly --with bokeh \
        e2e/fixtures/make_rich_outputs.py

Keep every library on its default CDN mode, the fixtures pin the hosts pages load from.
"""

import re
from pathlib import Path

import bokeh.embed
import bokeh.layouts
import bokeh.models
import bokeh.plotting
import bokeh.resources
import folium
import numpy as np
import plotly.graph_objects as go
import pydeck

OUT = Path(__file__).parent / "rich"
LON, LAT = 10.0, 51.0


def folium_map() -> None:
    m = folium.Map(location=[LAT, LON], zoom_start=5)
    folium.Marker([LAT, LON], tooltip="centre").add_to(m)
    m.save(OUT / "folium_map.html")


def pydeck_map() -> None:
    layer = pydeck.Layer(
        "ScatterplotLayer",
        data=[{"lon": LON, "lat": LAT}, {"lon": LON + 1, "lat": LAT + 1}],
        get_position="[lon, lat]",
        get_radius=20000,
        get_fill_color=[200, 30, 0],
    )
    deck = pydeck.Deck(
        layers=[layer],
        initial_view_state=pydeck.ViewState(latitude=LAT, longitude=LON, zoom=5),
    )
    deck.to_html(str(OUT / "pydeck_map.html"), open_browser=False, offline=False)


def plotly_maplibre() -> None:
    fig = go.Figure(
        go.Scattermap(lat=[LAT, LAT + 1], lon=[LON, LON + 1], mode="markers")
    )
    fig.update_layout(
        map={"style": "carto-positron", "center": {"lat": LAT, "lon": LON}, "zoom": 4}
    )
    fig.write_html(OUT / "plotly_maplibre.html", include_plotlyjs="cdn")


def plotly_geo() -> None:
    fig = go.Figure(
        go.Scattergeo(lat=[LAT, LAT + 1], lon=[LON, LON + 1], mode="markers")
    )
    fig.update_geos(scope="europe")
    fig.write_html(OUT / "plotly_geo.html", include_plotlyjs="cdn")


def plotly_scattergl() -> None:
    rng = np.random.default_rng(0)
    fig = go.Figure(
        go.Scattergl(x=rng.normal(size=500), y=rng.normal(size=500), mode="markers")
    )
    fig.write_html(OUT / "plotly_scattergl.html", include_plotlyjs="cdn")


def bokeh_customjs() -> None:
    plot = bokeh.plotting.figure(width=400, height=300)
    plot.scatter([1, 2, 3], [3, 1, 2])
    button = bokeh.models.Button(label="log")
    # CustomJS compiles its code with eval, hence 'unsafe-eval' in the policy.
    button.js_on_click(bokeh.models.CustomJS(code="console.log('clicked')"))
    html = bokeh.embed.file_html(
        bokeh.layouts.column(button, plot), bokeh.resources.CDN, "bokeh"
    )
    (OUT / "bokeh_customjs.html").write_text(html)


_RANDOM_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?<=_)[0-9a-f]{32}"
)


def pin_ids(path: Path) -> None:
    """Number per-run uuids in first-seen order so regenerating is reproducible."""
    html = path.read_text()
    seen: dict[str, str] = {}

    def pinned(match: re.Match[str]) -> str:
        return seen.setdefault(match.group(), f"{len(seen):032x}")

    html = _RANDOM_ID.sub(pinned, html)
    # Same shape the whitespace hooks leave, so a regenerated file stays a no-op diff.
    lines = [line.rstrip() for line in html.splitlines()]
    path.write_text("\n".join(lines).rstrip("\n") + "\n")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for build in (
        folium_map,
        pydeck_map,
        plotly_maplibre,
        plotly_geo,
        plotly_scattergl,
        bokeh_customjs,
    ):
        build()
    for path in sorted(OUT.glob("*.html")):
        pin_ids(path)


if __name__ == "__main__":
    main()
