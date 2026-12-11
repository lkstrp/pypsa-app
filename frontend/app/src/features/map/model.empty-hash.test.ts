import { expect, it } from "vitest"
import type { MapPayload } from "@/features/charts"
import type { ChartRenderResponse, MapSpec } from "@/lib/api/types"
import { layerSpecOf } from "./layer-fixture"
import { LAYER_TYPES } from "./layers/registry"
import { resolveLayers } from "./layers/resolve"
import { layerRows, specInstances } from "./model"

const modules = import.meta.glob<ChartRenderResponse>("@/features/charts/gallery/fixtures/*.json", {
  eager: true,
  import: "default",
})
const fx = Object.entries(modules).find(([f]) => f.endsWith("/grid.cells.json"))![1]

it("an unknown version (empty hash) does not read as a changed source", () => {
  const spec: MapSpec = {
    version: 1,
    layers: [layerSpecOf("a", fx.definition, { source: { kind: "file", path: "x", hash: "v1" } })],
  }
  const states = { a: { kind: "ready", hash: "", data: fx as unknown as MapPayload } as const }
  const ctx = {
    isDark: false,
    times: {},
    selection: [],
    viewBounds: null,
    interaction: "pan",
  } as const
  const r = resolveLayers(LAYER_TYPES, specInstances(spec), states, ctx)
  expect(layerRows(spec, r.layers)[0]!.status).toBe("ok")
})
