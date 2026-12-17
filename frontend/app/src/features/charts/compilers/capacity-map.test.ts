import { describe, expect, it } from "vitest"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { basemapViolations, colourViolations } from "@chart-gallery/invariants"
import { compileChart } from "./index"
import {
  compileOptions,
  fixture,
  legendLabels,
  legendOf,
  objectItems,
  one,
  seriesOf,
} from "@/test/fixtures/charts/test-fixtures"

describe("compileCapacityMap", () => {
  it("draws a pie per bus on the named basemap, framed on the buses", () => {
    const payload = fixture("capacity_map.capacity_map")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    const compiled = compileChart(payload, compileOptions(payload, false))
    const { option, height } = compiled
    const geo = one(option.geo, "geo")
    expect(geo.map).toBe("europe_countries")
    expect(compiled.basemap).toBe("europe_countries")
    expect(geo.roam).toBe(false)
    expect(geo.itemStyle).toMatchObject({
      areaColor: chartTheme(false).land,
      borderColor: chartTheme(false).landBorder,
      borderWidth: 0.5,
    })
    const lons = payload.data.pies.map((p) => p.lon)
    const lats = payload.data.pies.map((p) => p.lat)
    const [[west, north], [east, south]] = geo.boundingCoords ?? []
    expect(west).toBeLessThanOrEqual(Math.min(...lons) - 1.5)
    expect(east).toBeGreaterThanOrEqual(Math.max(...lons) + 1.5)
    expect(north).toBeGreaterThanOrEqual(Math.max(...lats) + 1)
    expect(south).toBeLessThanOrEqual(Math.min(...lats) - 1)
    const pies = seriesOf(option)
    expect(pies).toHaveLength(3)
    // area-true radii at a 28px cap over the fixture totals 2649.76, 4090.81 and 1533.60 MW
    pies.forEach((pie, i) => {
      if (pie.type !== "pie") throw new Error("expected a pie series")
      expect(pie.center).toEqual([
        payload.data.kind === "geo" ? payload.data.pies[i].lon : 0,
        payload.data.kind === "geo" ? payload.data.pies[i].lat : 0,
      ])
      expect(pie.radius).toBeCloseTo([22.535, 28, 17.144][i]!, 3)
      expect(pie.label?.show).toBe(false)
    })
    const [first] = pies
    if (first.type !== "pie") throw new Error("expected a pie series")
    expect(objectItems(first.data)[0].itemStyle?.color).toBe(
      carrierColor("gas", payload.carriers ?? {}, false),
    )
    expect(objectItems(first.data)[0].itemStyle).toMatchObject({
      borderColor: chartTheme(false).ink,
      borderWidth: 1.15,
    })
    expect(option.tooltip).toMatchObject({
      backgroundColor: chartTheme(false).surface,
      borderColor: chartTheme(false).steelLight,
    })
    expect(legendLabels(legendOf(option))).toEqual(["Gas", "Wind"])
    expect(height).toBe(480 + 21)
    expect(geo.bottom).toBe(8 + 21)
  })

  it("frames a network outside Europe on the empty map and names no basemap", () => {
    const payload = fixture("capacity_map.capacity_map.americas")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    const compiled = compileChart(payload, compileOptions(payload, false))
    expect(one(compiled.option.geo, "geo").map).toBe("empty")
    expect(compiled.basemap).toBeUndefined()
    expect(compiled.maps).toEqual([
      { key: "empty", geojson: { type: "FeatureCollection", features: [] } },
    ])
    expect(seriesOf(compiled.option)).toHaveLength(payload.data.pies.length)
  })

  it("keeps the Europe basemap for a network spanning the continent", () => {
    const payload = fixture("capacity_map.capacity_map")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    // PyPSA-Eur's reach: the padded box runs past the basemap's 33 and 72 degrees north
    const corners: [number, number][] = [
      [-10, 35],
      [34, 71],
      [12, 50],
    ]
    const pies = payload.data.pies.map((pie, i) => ({
      ...pie,
      lon: corners[i]![0],
      lat: corners[i]![1],
    }))
    const wide = { ...payload, data: { ...payload.data, pies } }
    const compiled = compileChart(wide, compileOptions(wide, false))
    expect(one(compiled.option.geo, "geo").map).toBe("europe_countries")
    expect(compiled.basemap).toBe("europe_countries")
  })

  it("compiles the scigrid map with a pie per bus and a legend of every carrier", () => {
    const payload = fixture("capacity_map.capacity_map.scigrid")
    const { option } = compileChart(payload, compileOptions(payload, true))
    expect(seriesOf(option)).toHaveLength(489)
    expect(legendLabels(legendOf(option)).length).toBe(15)
  })

  it("stands on the OpenStreetMap ground when the payload carries one", () => {
    const payload = fixture("capacity_map.capacity_map")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    const theme = chartTheme(false)
    const bbox: [number, number, number, number] = [-2, 40, 20, 58]
    const square = (x: number, y: number) => ({
      type: "Polygon",
      coordinates: [
        [
          [x, y],
          [x + 1, y],
          [x + 1, y + 1],
          [x, y],
        ],
      ],
    })
    const ground = {
      bbox,
      zoom: 5,
      areas: { water: square(0, 50), forest: square(5, 50) },
      lines: {
        countryBorder: [
          [
            [5, 45],
            [5, 55],
          ],
        ],
        motorway: [
          [
            [0, 45],
            [10, 45],
          ],
        ],
      },
      places: [
        { name: "Town", lon: 3, lat: 52, tier: 3 },
        { name: "Capital", lon: 4, lat: 51, tier: 0 },
      ],
      credit: "OpenFreeMap © OpenMapTiles © OpenStreetMap contributors",
    }
    const compiled = compileChart({ ...payload, ground }, compileOptions(payload, false))
    const { option } = compiled
    const geo = one(option.geo, "geo")
    expect(geo.map).toMatch(/^osm-/)
    expect(compiled.basemap).toBeUndefined()
    const registered = compiled.maps?.[0]?.geojson as {
      features: { properties: { name: string } }[]
    }
    expect(registered.features.map((f) => f.properties.name)).toEqual(["land", "forest", "water"])
    expect(geo.regions).toEqual([
      { name: "land", itemStyle: { areaColor: theme.land, borderWidth: 0 } },
      { name: "forest", itemStyle: { areaColor: theme.map.forest, borderWidth: 0 } },
      { name: "water", itemStyle: { areaColor: theme.map.water, borderWidth: 0 } },
    ])
    const [[west, north], [east, south]] = geo.boundingCoords ?? []
    expect([west, south, east, north]).toEqual(bbox)
    const series = seriesOf(option)
    const lines = series.flatMap((s) => (s.type === "lines" ? [s] : []))
    // the motorway cased under its road, the border over the data at continent weight
    expect(lines.map((s) => [s.name, s.z, s.lineStyle?.width])).toEqual([
      ["motorway", 1, 2.4],
      ["motorway", 1, 1.1],
      ["countryBorder", 3, 0.81],
    ])
    const places = series.find((s) => s.type === "scatter")
    if (places?.type !== "scatter") throw new Error("expected the towns")
    const towns = (places.data ?? []) as { name: string }[]
    expect(towns.map((d) => d.name)).toEqual(["Capital", "Town"])
    expect(series.filter((s) => s.type === "pie").every((s) => s.z === 5)).toBe(true)
    expect(option.graphic).toMatchObject([{ id: "credit", style: { text: ground.credit } }])
    const context = series.filter((s) => s.type !== "pie")
    expect(colourViolations({ geo, context, graphic: option.graphic }, theme)).toEqual([])
    expect(basemapViolations(compiled)).toEqual([])
  })
})
