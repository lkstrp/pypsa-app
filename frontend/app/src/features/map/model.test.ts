import { describe, expect, it, vi } from "vitest"
import type { MapPayload } from "@/features/charts"
import { layerSpecOf } from "./layer-fixture"
import type { ChartRenderResponse, MapLayerSpec, MapSpec } from "@/lib/api/types"
import type { LayerState } from "./layers/contract"
import { capacityMapType, geometryType, gridType, LAYER_TYPES } from "./layers/registry"
import { resolveLayers, routeHover } from "./layers/resolve"
import { layerRows, specInstances } from "./model"

const modules = import.meta.glob<ChartRenderResponse>("@/features/charts/gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixture = (name: string): ChartRenderResponse => {
  const hit = Object.entries(modules).find(([file]) => file.endsWith(`/${name}.json`))
  if (!hit) throw new Error(`no fixture ${name}`)
  return hit[1]
}

const NAMES = [
  "grid.cells",
  "grid.cells.classes",
  "geometry.choropleth",
  "geometry.points",
  "geometry.lines",
] as const

const layerOf = (name: string, extra: Partial<MapLayerSpec> = {}): MapLayerSpec =>
  layerSpecOf(`e-${name}`, fixture(name).definition, extra)

const specOf = (layers: MapLayerSpec[]): MapSpec => ({ version: 1, layers })

const ready = (name: string, hash = "h"): LayerState<unknown> => ({
  kind: "ready",
  hash,
  data: fixture(name) as unknown as MapPayload,
})

const spec = specOf(NAMES.map((n) => layerOf(n)))
const states = Object.fromEntries(NAMES.map((n) => [`e-${n}`, ready(n)]))
const ctx = {
  isDark: false,
  times: {},
  selection: [],
  viewBounds: null,
  interaction: "pan",
} as const

function resolve(s: MapSpec = spec, st: Record<string, LayerState<unknown>> = states) {
  const resolved = resolveLayers(LAYER_TYPES, specInstances(s), st, ctx)
  return { ...resolved, rows: layerRows(s, resolved.layers) }
}

describe("specInstances", () => {
  it("lists instances bottom-first with name, visibility and opacity from the spec", () => {
    const s = specOf([
      layerOf("grid.cells", { opacity: 0.3, name: "Wind" }),
      layerOf("geometry.points", { visible: false }),
    ])
    const out = specInstances(s)
    expect(out.map((i) => i.id)).toEqual(["e-grid.cells", "e-geometry.points"])
    expect(out[0]).toMatchObject({ type: "grid", visible: true, opacity: 0.3, name: "Wind" })
    expect(out[1]).toMatchObject({ visible: false, opacity: undefined, name: undefined })
  })

  it("keeps unchanged layers' scenes and skips type.build across opacity changes", () => {
    const spies = [gridType, geometryType, capacityMapType].map((t) => vi.spyOn(t, "build"))
    try {
      const first = resolveLayers(
        LAYER_TYPES,
        specInstances(
          specOf([layerOf("grid.cells", { opacity: 0.3 }), layerOf("geometry.points")]),
        ),
        states,
        ctx,
      )
      const built = spies.reduce((n, s) => n + s.mock.calls.length, 0)
      expect(built).toBe(2)
      const second = resolveLayers(
        LAYER_TYPES,
        specInstances(
          specOf([layerOf("grid.cells", { opacity: 0.5 }), layerOf("geometry.points")]),
        ),
        states,
        ctx,
      )
      expect(spies.reduce((n, s) => n + s.mock.calls.length, 0)).toBe(built)
      expect(second.groups[0]!.scene).not.toBe(first.groups[0]!.scene)
      expect(second.groups[1]!.scene).toBe(first.groups[1]!.scene)
    } finally {
      for (const s of spies) s.mockRestore()
    }
  })
})

describe("layerRows", () => {
  it("lists rows top-first with name, type, legend and an ok status", () => {
    const out = resolve().rows
    expect(out.map((r) => r.id)).toEqual([...NAMES].reverse().map((n) => `e-${n}`))
    const last = out[out.length - 1]!
    expect(last).toMatchObject({
      name: "cells.nc",
      type: "grid",
      status: "ok",
      hidden: false,
      stateText: null,
    })
    expect(last.legend?.name).toBeTruthy()
    expect(last.instance.id).toBe("e-grid.cells")
  })

  it("uses the layer's own name", () => {
    const s = specOf([layerOf("grid.cells", { name: "Wind" })])
    expect(resolve(s, states).rows[0]!.name).toBe("Wind")
  })

  it("marks a hidden layer, keeps its legend and leaves it out of the groups", () => {
    const s = specOf([layerOf("geometry.choropleth", { visible: false })])
    const { rows, groups } = resolve(s)
    expect(rows[0]).toMatchObject({ hidden: true, status: "ok" })
    expect(rows[0]!.legend).not.toBeNull()
    expect(groups).toHaveLength(0)
  })

  it("is changed when the ready hash differs from the saved one", () => {
    const s = specOf([layerOf("grid.cells")])
    const { rows, groups } = resolve(s, { "e-grid.cells": ready("grid.cells", "other") })
    expect(rows[0]!.status).toBe("changed")
    expect(groups).toHaveLength(1)
  })

  it("is ok when the layer has no saved hash", () => {
    const l = layerOf("grid.cells")
    const s = specOf([{ ...l, source: { kind: l.source.kind, path: l.source.path } }])
    expect(resolve(s, { "e-grid.cells": ready("grid.cells", "any") }).rows[0]!.status).toBe("ok")
  })

  it("is missing, with text and no scene, when the source is gone", () => {
    const s = specOf([layerOf("grid.cells")])
    const { rows, groups } = resolve(s, {
      "e-grid.cells": { kind: "missing", path: "cells.nc" },
    })
    expect(rows[0]).toMatchObject({ status: "missing", legend: null })
    expect(rows[0]!.stateText).toContain("cells.nc")
    expect(groups).toHaveLength(0)
  })

  it("gives a state render its text and no scene", () => {
    const s = specOf([layerOf("grid.cells")])
    const { rows, groups } = resolve(s, { "e-grid.cells": { kind: "state", text: "x is missing" } })
    expect(rows[0]).toMatchObject({ status: "ok", stateText: "x is missing", legend: null })
    expect(groups).toHaveLength(0)
  })

  it("gives a pending render no legend and no state text", () => {
    const s = specOf([layerOf("grid.cells")])
    expect(resolve(s, { "e-grid.cells": { kind: "pending" } }).rows[0]).toMatchObject({
      stateText: null,
      legend: null,
    })
  })

  it("gives a ready layer with a notice its text and keeps the legend", () => {
    const s = specOf([layerOf("grid.cells")])
    const notice = { text: "filling", code: "filling" }
    const row = resolve(s, {
      "e-grid.cells": { ...ready("grid.cells"), notice } as LayerState<unknown>,
    }).rows[0]
    expect(row?.stateText).toBe("filling")
    expect(row?.legend).not.toBeNull()
  })

  it("flags a ready layer's failure notice as an error but not a progress one", () => {
    const s = specOf([layerOf("grid.cells")])
    const withNotice = (notice: { text: string; code?: string }) =>
      resolve(s, { "e-grid.cells": { ...ready("grid.cells"), notice } as LayerState<unknown> })
        .rows[0]
    expect(withNotice({ text: "too large", code: "too_large" })?.stateError).toBe(true)
    expect(withNotice({ text: "frame failed" })?.stateError).toBe(true)
    expect(withNotice({ text: "filling", code: "filling" })?.stateError).toBe(false)
  })

  it("carries a layer's clock note", () => {
    const s = specOf([layerOf("grid.cells")])
    const resolved = resolveLayers(LAYER_TYPES, specInstances(s), states, ctx)
    const note = "No data at 2020, showing 2019"
    expect(layerRows(s, resolved.layers, { "e-grid.cells": note })[0]?.note).toBe(note)
  })

  it("keeps the row order equal to the reversed group order", () => {
    const { rows, groups } = resolve()
    expect(rows.map((r) => r.id)).toEqual(groups.map((g) => g.id).reverse())
  })
})

describe("bounds", () => {
  it("has none when nothing is visible", () => {
    expect(resolve(specOf(NAMES.map((n) => layerOf(n, { visible: false })))).bounds).toBeNull()
  })
})

describe("routed hover", () => {
  it("gives two blocks where two layers overlap, and none for a miss or an unknown layer", () => {
    const { layers } = resolve()
    const cell = {
      kind: "cell",
      id: "grid",
      layer: "e-grid.cells",
      column: 1,
      row: 1,
    } as const
    const region = {
      kind: "shape",
      id: "0",
      layer: "e-geometry.choropleth",
    } as const
    const hits = routeHover(layers, [region, cell])
    expect(hits.map((h) => h.id)).toEqual(["e-geometry.choropleth", "e-grid.cells"])
    expect(hits[0]!.hover.kind).toBe("feature")
    expect(hits[1]!.hover.kind).toBe("cell")
    expect(routeHover(layers, [{ ...region, id: "99999" }])).toEqual([])
    expect(routeHover(layers, [{ ...region, layer: "nope" }])).toEqual([])
  })
})

describe("capacity map layer", () => {
  const name = "capacity_map.capacity_map"
  const resolved = resolveLayers(
    LAYER_TYPES,
    specInstances(specOf([layerOf(name)])),
    { [`e-${name}`]: ready(name) },
    ctx,
  )

  it("takes its file from the first network", () => {
    const def = fixture(name).definition
    expect(def.source).toBe("capacity_map")
    expect(resolved.layers[0]!.instance.source.path).toBe(
      "networks" in def ? def.networks[0] : undefined,
    )
  })

  it("draws points in its own group", () => {
    expect(resolved.groups.map((g) => g.id)).toEqual([`e-${name}`])
    expect(resolved.groups[0]!.scene.points.length).toBeGreaterThan(0)
  })
})
