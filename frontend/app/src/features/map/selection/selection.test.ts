/** The map holds one selection, owned by one active layer. */
import { describe, expect, it } from "vitest"
import type { ScenePick } from "@/components/map"
import {
  applyLasso,
  applyPick,
  clearSelection,
  setActive,
  type MapSelection,
  type SelectionLayer,
} from "./selection"

const typed = (prefix: string): SelectionLayer["type"] => ({
  select: (_d, pick, current, additive) => {
    const key = `${prefix}:${pick.id}`
    if (!additive) return [key]
    return current.includes(key) ? current.filter((k) => k !== key) : [...current, key]
  },
  lasso: (_d, hits) => hits.map((h) => `${prefix}:${h.id}`),
  search: (_d, q) => [{ id: `${prefix}:${q}`, label: q }],
})

const layers: SelectionLayer[] = [
  { id: "a", type: typed("a"), data: null },
  { id: "b", type: typed("b"), data: null },
  { id: "plain", type: {}, data: null },
]
const pt = (id: string, layer: string): ScenePick => ({
  kind: "point",
  id,
  layer,
})
const sel = (active: string | null, keys: string[]): MapSelection => ({
  active,
  keys,
})

describe("applyPick", () => {
  it("a click on B's bus while A has a selection makes B active and drops A's keys", () => {
    expect(applyPick(sel("a", ["a:x"]), [pt("y", "b")], layers, false)).toEqual(sel("b", ["b:y"]))
  })

  it("takes the topmost pick only", () => {
    expect(applyPick(sel(null, []), [pt("y", "b"), pt("x", "a")], layers, false)).toEqual(
      sel("b", ["b:y"]),
    )
  })

  it("an additive click on the active layer toggles within its keys", () => {
    expect(applyPick(sel("a", ["a:x"]), [pt("y", "a")], layers, true)).toEqual(
      sel("a", ["a:x", "a:y"]),
    )
  })

  it("an additive click on another layer still starts fresh", () => {
    expect(applyPick(sel("a", ["a:x"]), [pt("y", "b")], layers, true)).toEqual(sel("b", ["b:y"]))
  })

  it("a type without select becomes active with no keys", () => {
    expect(applyPick(sel("a", ["a:x"]), [pt("y", "plain")], layers, false)).toEqual(
      sel("plain", []),
    )
  })

  it("no picks clears the keys and keeps the active layer", () => {
    expect(applyPick(sel("a", ["a:x"]), [], layers, false)).toEqual(sel("a", []))
  })

  it("a pick on an unknown layer changes nothing", () => {
    const before = sel("a", ["a:x"])
    expect(applyPick(before, [pt("y", "gone")], layers, false)).toBe(before)
  })
})

describe("applyLasso", () => {
  it("selects through the active layer and ignores hits on others", () => {
    const hits = [pt("x", "a"), pt("y", "b")]
    expect(applyLasso(sel("a", []), hits, layers, false)).toEqual(sel("a", ["a:x"]))
  })

  it("does nothing without an active layer", () => {
    const before = sel(null, [])
    expect(applyLasso(before, [pt("x", "a")], layers, false)).toBe(before)
  })

  it("does nothing when the active type has no lasso", () => {
    const before = sel("plain", [])
    expect(applyLasso(before, [pt("x", "plain")], layers, false)).toBe(before)
  })
})

describe("clearSelection and setActive", () => {
  it("clear empties the keys and keeps the active layer", () => {
    expect(clearSelection(sel("a", ["a:x"]))).toEqual(sel("a", []))
  })

  it("setActive to another layer drops the keys", () => {
    expect(setActive(sel("a", ["a:x"]), "b")).toEqual(sel("b", []))
  })

  it("setActive to the active layer keeps the keys", () => {
    const before = sel("a", ["a:x"])
    expect(setActive(before, "a")).toBe(before)
  })
})
