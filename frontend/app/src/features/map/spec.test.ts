import { describe, expect, it } from "vitest"
import type { MapLayerSpec, MapSpec } from "@/lib/api/types"
import {
  addLayer,
  duplicateLayer,
  layerName,
  markSeen,
  moveLayers,
  newLayerId,
  patchLayer,
  removeLayer,
  repairSource,
  seedHashes,
  hashKey,
} from "./spec"

const layer = (id: string, extra: Partial<MapLayerSpec> = {}): MapLayerSpec => ({
  id,
  type: "grid",
  source: { kind: "file", path: `data/${id}.tif` },
  params: { palette: "viridis" },
  visible: true,
  ...extra,
})

const spec = (...ids: string[]): MapSpec => ({ version: 1, layers: ids.map((id) => layer(id)) })
const ids = (s: MapSpec) => s.layers!.map((l) => l.id)

describe("spec edits", () => {
  it("addLayer lands on top, the end of the bottom-first list", () => {
    expect(ids(addLayer(spec("a", "b"), layer("c")))).toEqual(["a", "b", "c"])
  })

  it("moveLayers takes the order top first", () => {
    expect(ids(moveLayers(spec("a", "b", "c"), ["a", "c", "b"]))).toEqual(["b", "c", "a"])
  })

  it("patchLayer changes one layer and leaves the others", () => {
    const next = patchLayer(spec("a", "b"), "a", { visible: false })
    expect(next.layers![0]!.visible).toBe(false)
    expect(next.layers![1]!.visible).toBe(true)
  })

  it("removeLayer drops the layer", () => {
    expect(ids(removeLayer(spec("a", "b"), "a"))).toEqual(["b"])
  })

  it("duplicateLayer inserts a copy with a new id and a copy name", () => {
    const next = duplicateLayer(spec("a", "b"), "a")
    expect(next.layers).toHaveLength(3)
    const copy = next.layers![1]!
    expect(copy.id).not.toBe("a")
    expect(copy.name).toBe("a.tif copy")
    expect(copy.params).toEqual({ palette: "viridis" })
  })

  it("markSeen stores the hash on the source", () => {
    const next = markSeen(spec("a"), "a", "h1")
    expect(next.layers![0]!.source).toEqual({ kind: "file", path: "data/a.tif", hash: "h1" })
  })

  it("seedHashes stores the first ready hash where none is saved", () => {
    const base = { ...spec("a", "b", "c") }
    base.layers![1] = layer("b", { source: { kind: "file", path: "data/b.tif", hash: "old" } })
    const key = (id: string) => hashKey(id, { kind: "file", path: `data/${id}.tif` })
    const next = seedHashes(base, { [key("a")]: "h1", [key("b")]: "h2" })
    expect(next.layers![0]!.source.hash).toBe("h1")
    expect(next.layers![1]!.source.hash).toBe("old")
    expect(next.layers![2]!.source.hash).toBeUndefined()
  })

  it("seedHashes skips a hash read from another source than the layer now has", () => {
    const base = spec("a")
    const stale = hashKey("a", { kind: "file", path: "data/old.tif" })
    expect(seedHashes(base, { [stale]: "h1" })).toBe(base)
  })

  it("seedHashes returns the same spec when nothing needs a hash", () => {
    const base = markSeen(spec("a"), "a", "h0")
    expect(seedHashes(base, { [hashKey("a", base.layers![0]!.source)]: "h1" })).toBe(base)
    const bare = spec("a")
    expect(seedHashes(bare, {})).toBe(bare)
  })

  it("repairSource swaps the source and keeps params", () => {
    const next = repairSource(spec("a"), "a", { kind: "file", path: "data/new.tif" })
    expect(next.layers![0]!.source).toEqual({ kind: "file", path: "data/new.tif" })
    expect(next.layers![0]!.params).toEqual({ palette: "viridis" })
  })

  it("layerName falls back to the source basename", () => {
    expect(layerName(layer("a"))).toBe("a.tif")
    expect(layerName(layer("a", { name: "Wind" }))).toBe("Wind")
  })

  it("newLayerId is unique", () => {
    expect(newLayerId()).not.toBe(newLayerId())
  })
})
