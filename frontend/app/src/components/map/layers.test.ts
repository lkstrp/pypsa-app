import { WebMercatorViewport, type Layer } from "@deck.gl/core"
import { beforeAll, describe, expect, it } from "vitest"
import { MOTION } from "@/lib/chart-style"
import {
  buildBaseLayers,
  buildGlyphLayers,
  newShapeCache,
  type LayerMotion,
  type ShapeCache,
} from "./layers"
import type { LngLat, Scene, SceneLine, ScenePoint, SceneRaster, SceneShape } from "./scene"

beforeAll(() => {
  if (typeof globalThis.ImageData === "undefined") {
    class FakeImageData {
      data: Uint8ClampedArray
      width: number
      height: number
      constructor(data: Uint8ClampedArray, width: number, height: number) {
        this.data = data
        this.width = width
        this.height = height
      }
    }
    ;(globalThis as unknown as { ImageData: unknown }).ImageData = FakeImageData
  }
})

const base = (s: Scene, prefix = "", pickable = true, shapes?: ShapeCache): Layer[] =>
  buildBaseLayers(s, prefix, pickable, shapes).layers
const glyphs = (s: Scene, zoom: number, theme: "light" | "dark", prefix = "", pickable = true) =>
  buildGlyphLayers(s, zoom, theme, prefix, pickable).layers

/** A layer's rows and accessors, untyped, since the fixtures reach past what `Layer`'s own type keeps. */
const rows = <T>(layer: Layer): T[] => layer.props.data as T[]
const props = (layer: Layer): Record<string, unknown> =>
  layer.props as unknown as Record<string, unknown>
const byId = (layers: Layer[], id: string): Layer => {
  const layer = layers.find((l) => l.id === id)
  if (!layer) throw new Error(`no layer ${id}`)
  return layer
}

const WIND: [number, number, number] = [0x11, 0x22, 0x33]
const SOLAR: [number, number, number] = [0x44, 0x55, 0x66]
const GREY: [number, number, number] = [128, 128, 128]

function point(overrides: Partial<ScenePoint>): ScenePoint {
  return {
    id: "A",
    position: [0, 0],
    radiusPx: 10,
    fill: GREY,
    wedges: [],
    alpha: 1,
    ring: false,
    ...overrides,
  }
}

function line(overrides: Partial<SceneLine>): SceneLine {
  return {
    id: "L_AB",
    layer: "Line:",
    path: [
      [0, 0],
      [10, 0],
    ],
    widthPx: 4,
    color: GREY,
    alpha: 1,
    ring: false,
    ...overrides,
  }
}

const scene = (overrides: Partial<Scene>): Scene => ({
  points: [],
  lines: [],
  rasters: [],
  shapes: [],
  hidden: new Set(),
  ...overrides,
})

interface PolygonRow {
  id: string
  polygon: LngLat[]
  color: number[]
}

describe("buildBaseLayers", () => {
  it("returns the shapes, edges and dots layers, in that order", () => {
    expect(base(scene({})).map((l) => l.id)).toEqual(["shapes", "edges", "dots"])
  })

  it("draws a line along its path at its width, colour and alpha, keyed by the scene id", () => {
    const edges = byId(base(scene({ lines: [line({ color: WIND, alpha: 0.35 })] })), "edges")
    const [row] = rows<{
      id: string
      path: LngLat[]
      color: number[]
      width: number
    }>(edges!)
    expect(row).toEqual({
      id: "L_AB",
      path: [
        [0, 0],
        [10, 0],
      ],
      color: [0x11, 0x22, 0x33, 89],
      width: 4,
    })
    expect(props(edges!).pickable).toBe(true)
  })

  it("skips the lines of a hidden layer and never writes the caller's set", () => {
    const hidden = new Set(["Line:"])
    const lines = [
      line({ id: "L_AB", layer: "Line:" }),
      line({ id: "T_BC", layer: "Transformer:" }),
    ]
    const edges = byId(base(scene({ lines, hidden })), "edges")
    expect(rows<{ id: string }>(edges!).map((r) => r.id)).toEqual(["T_BC"])
    expect(hidden).toEqual(new Set(["Line:"]))
  })

  it("draws a ring: true line at widthPx + 2 in its own colour, fully opaque", () => {
    const lines = [
      line({ id: "S", widthPx: 4, color: WIND, alpha: 0.35, ring: true }),
      line({ id: "N", widthPx: 4, color: WIND, alpha: 0.35 }),
    ]
    const edges = byId(base(scene({ lines })), "edges")
    expect(
      rows<{ id: string; color: number[]; width: number }>(edges!).map(({ id, color, width }) => ({
        id,
        color,
        width,
      })),
    ).toEqual([
      { id: "S", color: [0x11, 0x22, 0x33, 255], width: 6 },
      { id: "N", color: [0x11, 0x22, 0x33, 89], width: 4 },
    ])
  })

  it("draws a point without a wedge value as a dot of its radius in its fill, a pie as an invisible one", () => {
    const dot = point({
      id: "Z",
      position: [3, 4],
      radiusPx: 2,
      fill: WIND,
      alpha: 0.35,
    })
    const dots = byId(
      base(
        scene({
          points: [
            { ...dot, wedges: [{ value: 0, color: SOLAR }] },
            point({ id: "P", wedges: [{ value: 1, color: SOLAR }] }),
          ],
        }),
      ),
      "dots",
    )
    expect(rows<unknown>(dots!)).toEqual([
      { id: "Z", position: [3, 4], radius: 2, color: [0x11, 0x22, 0x33, 89] },
      { id: "P", position: [0, 0], radius: 0, color: [128, 128, 128, 0] },
    ])
    expect(props(dots!).pickable).toBe(true)
  })
})

describe("buildGlyphLayers", () => {
  it("returns the flows, pies and selected layers, in that order", () => {
    expect(glyphs(scene({}), 4, "light").map((l) => l.id)).toEqual(["flows", "pies", "selected"])
  })

  it("emits two half polygons per wedge, neighbours sharing the boundary angle, in the wedge's colour and the point's alpha", () => {
    const pie = point({
      wedges: [
        { value: 6, color: WIND },
        { value: 4, color: SOLAR },
      ],
      alpha: 0.35,
    })
    const pies = byId(glyphs(scene({ points: [pie] }), 4, "light"), "pies")
    const wedges = rows<PolygonRow>(pies)
    const wind = [0x11, 0x22, 0x33, 89]
    const solar = [0x44, 0x55, 0x66, 89]
    expect(wedges.map((w) => w.id)).toEqual(["A", "A", "A", "A"])
    expect(wedges.map((w) => w.color)).toEqual([wind, wind, solar, solar])
    // each half's last arc point and the next one's first arc point sit at the same angle
    for (let i = 1; i < wedges.length; i++) {
      const last = wedges[i - 1]!.polygon.at(-2)!
      const first = wedges[i]!.polygon[1]!
      expect(last[0]).toBeCloseTo(first[0])
      expect(last[1]).toBeCloseTo(first[1])
    }
    expect(props(pies).pickable).toBe(true)
  })

  it("keeps a wedge's vertex count and area above zero at any share, so it can shrink to nothing", () => {
    const halves = (a: number, b: number) => {
      const pie = point({
        wedges: [
          { value: a, color: WIND },
          { value: b, color: SOLAR },
        ],
      })
      return rows<PolygonRow>(byId(glyphs(scene({ points: [pie] }), 4, "light"), "pies"))
    }
    const counts = (a: number, b: number) => halves(a, b).map((r) => r.polygon.length)
    expect(counts(1, 9)).toEqual(counts(5, 5))
    expect(counts(0, 10)).toEqual(counts(5, 5))
    const [, first, second] = halves(0, 10)[0]!.polygon
    expect(first).not.toEqual(second)
  })

  it("draws a dot point as no pie", () => {
    const pies = byId(glyphs(scene({ points: [point({})] }), 4, "light"), "pies")
    expect(rows<unknown>(pies)).toHaveLength(0)
  })

  it("draws a split glyph's upper wedges above and lower wedges below, both starting at 3 o'clock", () => {
    const split = point({
      position: [5, 5],
      radiusPx: 10,
      wedges: [{ value: 10, color: WIND }],
      lower: { radiusPx: 6, wedges: [{ value: 4, color: SOLAR }] },
    })
    const pies = byId(glyphs(scene({ points: [split] }), 4, "light"), "pies")
    const wedges = rows<PolygonRow>(pies)
    expect(wedges.map((w) => w.color.slice(0, 3))).toEqual([WIND, WIND, SOLAR, SOLAR])
    const [upper, , lower] = wedges
    // polygon[0] is the centre, [1] the arc's first point: east of centre for both halves
    expect(upper!.polygon[1]![1]).toBeCloseTo(5)
    expect(upper!.polygon[1]![0]).toBeGreaterThan(5)
    expect(lower!.polygon[1]![1]).toBeCloseTo(5)
    expect(lower!.polygon[1]![0]).toBeGreaterThan(5)
    // the upper arc's midpoint lies north of centre, the lower arc's south
    const mid = (poly: LngLat[]) => poly[Math.floor(poly.length / 2)]!
    expect(mid(upper!.polygon)[1]).toBeGreaterThan(5)
    expect(mid(lower!.polygon)[1]).toBeLessThan(5)
    // the lower half is drawn at its own radius
    expect(Math.abs(lower!.polygon[1]![0] - 5)).toBeLessThan(Math.abs(upper!.polygon[1]![0] - 5))
  })

  it("adds a pickable flow triangle per arrow, tip toward the path end for direction 1 and the start for -1", () => {
    const forward = line({ id: "F", arrow: { headPx: 12, direction: 1 } })
    const backward = line({
      id: "B",
      path: [
        [10, 0],
        [10, 10],
      ],
      arrow: { headPx: 12, direction: -1 },
    })
    const plain = line({ id: "P" })
    const flows = byId(glyphs(scene({ lines: [forward, backward, plain] }), 4, "light"), "flows")
    const triangles = rows<PolygonRow>(flows)
    expect(triangles.map((t) => t.id)).toEqual(["F", "B"])
    expect(triangles[0]!.polygon[0]![0]).toBeGreaterThan(5)
    expect(triangles[1]!.polygon[0]![1]).toBeLessThan(5)
    expect(props(flows).pickable).toBe(true)
  })

  it("skips the arrows of a hidden layer, same filter as the edges", () => {
    const lines = [
      line({ id: "F", layer: "Line:", arrow: { headPx: 12, direction: 1 } }),
      line({ id: "G", layer: "Link:", arrow: { headPx: 12, direction: 1 } }),
    ]
    const flows = byId(glyphs(scene({ lines, hidden: new Set(["Line:"]) }), 4, "light"), "flows")
    expect(rows<{ id: string }>(flows).map((r) => r.id)).toEqual(["G"])
  })

  it("draws an invisible triangle with area for a zero head and none for a degenerate path", () => {
    const lines = [
      line({ id: "zero", arrow: { headPx: 0, direction: 1 } }),
      line({
        id: "dot",
        path: [
          [1, 1],
          [1, 1],
        ],
        arrow: { headPx: 12, direction: 1 },
      }),
    ]
    const flows = byId(glyphs(scene({ lines }), 4, "light"), "flows")
    const drawn = rows<PolygonRow>(flows)
    expect(drawn.map((r) => r.id)).toEqual(["zero"])
    const degPerPx = 360 / (512 * 2 ** 4)
    const [[x0, y0], [x1, y1], [x2, y2]] = drawn[0].polygon
    const areaPx = Math.abs((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)) / 2 / degPerPx ** 2
    expect(areaPx).toBeGreaterThan(0)
    expect(areaPx).toBeLessThan(0.01)
  })

  it("draws a full circle with 32 arc segments", () => {
    const points = [point({ wedges: [{ value: 1, color: WIND }] })]
    const drawn = rows<PolygonRow>(byId(glyphs(scene({ points }), 4, "light"), "pies"))
    // Each half is centre, arc points, centre.
    expect(drawn.reduce((sum, { polygon }) => sum + polygon.length - 3, 0)).toBe(32)
  })

  it.each([1, 8, 20])("keeps every corner of a split half at zero, at zoom %i", (zoom) => {
    const wedges = [
      { value: 0, color: WIND },
      { value: 0, color: SOLAR },
    ]
    const points = [
      point({
        position: [10.1, 51.8],
        wedges: [{ value: 3, color: WIND }],
        lower: { radiusPx: 0, wedges },
      }),
    ]
    const drawn = rows<PolygonRow>(byId(glyphs(scene({ points }), zoom, "light"), "pies"))
    expect(drawn).toHaveLength(6)
    const degPerPx = 360 / (512 * 2 ** zoom)
    for (const { polygon } of drawn.slice(2))
      for (const [lng] of polygon) expect(Math.abs(lng - 10.1) / degPerPx).toBeLessThan(0.1)
    const view = new WebMercatorViewport({ zoom })
    for (const { polygon } of drawn) {
      // deck.gl drops a corner that lines up with its projected neighbours.
      const ring = polygon.slice(0, -1).map((p) => view.projectFlat([...p]))
      const turns = ring.map(([x, y], i) => {
        const [px, py] = ring.at(i - 1)!
        const [nx, ny] = ring[(i + 1) % ring.length]
        return Math.sign((x - px) * (ny - y) - (y - py) * (nx - x))
      })
      expect(turns[0]).not.toBe(0)
      expect(new Set(turns).size).toBe(1)
    }
  })

  it("rings a ring: true point at radiusPx + 2 in the theme foreground", () => {
    const points = [point({ id: "A", radiusPx: 10, ring: true }), point({ id: "B", radiusPx: 4 })]
    const light = byId(glyphs(scene({ points }), 4, "light"), "selected")
    expect(rows<unknown>(light)).toEqual([{ id: "A", position: [0, 0], radius: 12 }])
    expect(props(light).getLineColor).toEqual([10, 10, 10, 255])
    expect(props(light).pickable).toBe(false)
    const dark = byId(glyphs(scene({ points }), 4, "dark"), "selected")
    expect(props(dark).getLineColor).toEqual([245, 245, 245, 255])
  })
})

describe("raster and shape layers", () => {
  const raster: SceneRaster = {
    id: "r1",
    bounds: { west: -10, south: 35, east: 5, north: 50 },
    width: 1,
    height: 1,
    pixels: new Uint8ClampedArray([1, 2, 3, 255]),
    alpha: 0.8,
  }
  const shape = (id: string, overrides: Partial<SceneShape> = {}): SceneShape => ({
    id,
    geometry: { type: "Point", coordinates: [0, 0] },
    fill: [10, 20, 30],
    stroke: null,
    widthPx: 1,
    radiusPx: 4,
    alpha: 0.5,
    ...overrides,
  })

  it("draws a raster as a nearest-sampled bitmap with its bounds and opacity", () => {
    const layers = base(scene({ rasters: [raster] }))
    const bitmap = byId(layers, "raster:r1")
    const p = props(bitmap)
    expect(p.bounds).toEqual([-10, 35, 5, 50])
    expect(p.opacity).toBe(0.8)
    expect(p.pickable).toBe(true)
    expect(p.textureParameters).toEqual({
      minFilter: "nearest",
      magFilter: "nearest",
    })
    expect(p.image).toBeInstanceOf(ImageData)
  })

  it("draws shapes as one layer whose features carry the ids", () => {
    const layers = base(
      scene({
        shapes: [shape("a"), shape("b", { fill: null, stroke: [1, 1, 1] })],
      }),
    )
    const data = props(byId(layers, "shapes")).data as {
      features: { properties: { id: string } }[]
    }
    expect(data.features.map((f) => f.properties.id)).toEqual(["a", "b"])
  })

  it("carries the alpha as layer opacity and keeps the data and image on an alpha-only change", () => {
    const a = scene({ rasters: [raster], shapes: [shape("a"), shape("b")] })
    const b = scene({
      rasters: [{ ...raster, alpha: 0.2 }],
      shapes: a.shapes.map((s) => ({ ...s, alpha: 0.2 })),
    })
    const cache = newShapeCache()
    const first = base(a, "", true, cache)
    const second = base(b, "", true, cache)
    expect(props(byId(first, "shapes")).opacity).toBe(0.5)
    expect(props(byId(second, "shapes")).opacity).toBe(0.2)
    expect(props(byId(second, "shapes")).data).toBe(props(byId(first, "shapes")).data)
    expect(props(byId(second, "raster:r1")).opacity).toBe(0.2)
    expect(props(byId(second, "raster:r1")).image).toBe(props(byId(first, "raster:r1")).image)
  })

  it("builds separate data for builds with separate shape caches", () => {
    const s = scene({ shapes: [shape("a")] })
    expect(props(byId(base(s), "shapes")).data).not.toBe(props(byId(base(s), "shapes")).data)
  })

  it("orders rasters, shapes, edges, dots", () => {
    const layers = base(scene({ rasters: [raster], shapes: [shape("a")] }))
    expect(layers.map((l) => l.id)).toEqual(["raster:r1", "shapes", "edges", "dots"])
  })

  it("builds edges and dots and no raster for an empty scene", () => {
    expect(base(scene({})).map((l) => l.id)).toEqual(["shapes", "edges", "dots"])
  })
})

describe("group prefixes and the pick index", () => {
  const pt = point({ id: "A" })
  const sh: SceneShape = {
    id: "A",
    geometry: { type: "Point", coordinates: [0, 0] },
    fill: GREY,
    stroke: null,
    widthPx: 1,
    radiusPx: 3,
    alpha: 1,
  }
  const rs: SceneRaster = {
    id: "A",
    bounds: { west: 0, south: 0, east: 1, north: 1 },
    width: 1,
    height: 1,
    pixels: new Uint8ClampedArray(4),
    alpha: 1,
  }
  const full = scene({
    points: [pt],
    lines: [line({ id: "A" })],
    shapes: [sh],
    rasters: [rs],
  })

  it("namespaces every deck id with the group id", () => {
    expect(base(full, "g").map((l) => l.id)).toEqual([
      "g/raster:A",
      "g/shapes",
      "g/edges",
      "g/dots",
    ])
    expect(glyphs(full, 4, "light", "g").map((l) => l.id)).toEqual([
      "g/flows",
      "g/pies",
      "g/selected",
    ])
  })

  it("keeps the bare ids for the empty prefix", () => {
    expect(base(full).map((l) => l.id)).toEqual(["raster:A", "shapes", "edges", "dots"])
  })

  it("indexes each deck id to its group, kind and raster id", () => {
    const built = buildBaseLayers(full, "g", true)
    expect(built.index.get("g/raster:A")).toEqual({
      group: "g",
      kind: "raster",
      rasterId: "A",
    })
    expect(built.index.get("g/shapes")).toEqual({ group: "g", kind: "shapes" })
    expect(built.index.get("g/edges")).toEqual({ group: "g", kind: "edges" })
    const glyph = buildGlyphLayers(full, 4, "light", "g", true)
    expect(glyph.index.get("g/pies")).toEqual({ group: "g", kind: "pies" })
    expect(glyph.index.get("g/flows")).toEqual({ group: "g", kind: "flows" })
  })

  it("makes every layer unpickable when told so", () => {
    for (const l of [...base(full, "g", false), ...glyphs(full, 4, "light", "g", false)])
      expect(props(l).pickable).toBe(false)
    for (const l of base(full, "g", true)) expect(props(l).pickable).toBe(true)
  })
})

describe("layer motion", () => {
  const SETTLE = { duration: MOTION.settleMs }
  const UPDATE = { duration: MOTION.update.durationMs, easing: MOTION.update.easing }
  const moving = scene({
    points: [
      point({ id: "bus", ring: true }),
      point({ id: "pie", wedges: [{ value: 1, color: WIND }] }),
    ],
    lines: [line({ id: "L1", arrow: { headPx: 8, direction: 1 } })],
    rasters: [
      {
        id: "r",
        bounds: { west: 0, south: 0, east: 1, north: 1 },
        width: 1,
        height: 1,
        pixels: new Uint8ClampedArray(4),
        alpha: 1,
      },
    ],
    shapes: [
      {
        id: "s",
        geometry: { type: "Point", coordinates: [0, 0] },
        fill: WIND,
        stroke: null,
        widthPx: 1,
        radiusPx: 3,
        alpha: 1,
      },
    ],
  })
  const transitions = (layer: Layer) =>
    (props(layer).transitions ?? undefined) as Record<string, unknown> | undefined
  const allBuilt = (motion: LayerMotion, s: Scene = moving) => {
    const b = buildBaseLayers(s, "g", true, undefined, motion)
    const g = buildGlyphLayers(s, 5, "light", "g", true, motion)
    return { b, g, layers: [...b.layers, ...g.layers] }
  }
  const sameRows = (s: Scene = moving) => ({
    previous: new Map([
      ...allBuilt({ previous: null }, s).b.rowIds,
      ...allBuilt({ previous: null }, s).g.rowIds,
    ]),
  })

  it("records each animated layer's row ids in draw order", () => {
    const { b, g } = allBuilt({ previous: null })
    expect(b.rowIds.get("g/edges")).toEqual(["L1"])
    expect(b.rowIds.get("g/dots")).toEqual(["bus", "pie"])
    expect(g.rowIds.get("g/flows")).toEqual(["L1"])
    expect(g.rowIds.get("g/pies")).toEqual(["pie", "pie"])
    expect(g.rowIds.get("g/selected")).toEqual(["bus"])
  })

  it("tweens the colour and size accessors over the update duration when the rows are unchanged", () => {
    const { layers } = allBuilt(sameRows())
    const at = (id: string) => transitions(byId(layers, id))
    expect(at("g/edges")).toEqual({ getColor: UPDATE, getWidth: UPDATE })
    expect(at("g/dots")).toEqual({ getFillColor: UPDATE, getRadius: UPDATE })
    expect(at("g/flows")).toEqual({ getPolygon: UPDATE, getFillColor: UPDATE })
    expect(at("g/pies")).toEqual({ getPolygon: UPDATE, getFillColor: UPDATE })
    expect(at("g/selected")).toEqual({ getRadius: UPDATE })
  })

  it("tweens every row when one bus loses a carrier, one its whole pie and one line its flow", () => {
    const at = (solar: number, only: number, headPx: number) =>
      scene({
        points: [
          point({
            id: "A",
            wedges: [
              { value: 1, color: WIND },
              { value: solar, color: SOLAR },
            ],
          }),
          point({ id: "B", wedges: [{ value: only, color: WIND }] }),
        ],
        lines: [line({ id: "L1", arrow: { headPx, direction: 1 } })],
      })
    const { layers } = allBuilt(sameRows(at(1, 1, 8)), at(0, 0, 0))
    expect(transitions(byId(layers, "g/pies"))?.getPolygon).toEqual(UPDATE)
    expect(transitions(byId(layers, "g/dots"))?.getRadius).toEqual(UPDATE)
    expect(transitions(byId(layers, "g/flows"))?.getPolygon).toEqual(UPDATE)
  })

  it("carries the settle duration with no previous build, as on a zoom, selection or theme rebuild", () => {
    const { layers } = allBuilt({ previous: null })
    expect(transitions(byId(layers, "g/edges"))).toEqual({ getColor: SETTLE, getWidth: SETTLE })
    expect(transitions(byId(layers, "g/pies"))).toEqual({
      getPolygon: SETTLE,
      getFillColor: SETTLE,
    })
  })

  it("settles instead of tweening when the row ids changed", () => {
    const previous = new Map([
      ["g/edges", ["other"]],
      ["g/dots", ["bus", "pie", "extra"]],
      ["g/pies", ["pie", "pie"]],
    ])
    const { layers } = allBuilt({ previous })
    expect(transitions(byId(layers, "g/edges"))).toEqual({ getColor: SETTLE, getWidth: SETTLE })
    expect(transitions(byId(layers, "g/dots"))).toEqual({ getFillColor: SETTLE, getRadius: SETTLE })
    expect(transitions(byId(layers, "g/flows"))).toEqual({
      getPolygon: SETTLE,
      getFillColor: SETTLE,
    })
    expect(transitions(byId(layers, "g/pies"))).toEqual({
      getPolygon: UPDATE,
      getFillColor: UPDATE,
    })
  })

  it("sets no transitions under reduced motion", () => {
    for (const layer of allBuilt(null).layers) expect(transitions(layer)).toBeUndefined()
  })

  it("gives rasters and shapes no transitions", () => {
    const { layers } = allBuilt(sameRows())
    for (const id of ["g/raster:r", "g/shapes"])
      expect(transitions(byId(layers, id))).toBeUndefined()
  })
})
