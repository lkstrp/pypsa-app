import { describe, expect, it } from "vitest"
import "../kinds"
import { applyAdds, type Adds } from "./assistant"
import { normalize, type Group, type Layout, type SurfaceRef, type Tab } from "./model"

const ref = (id: string): SurfaceRef => ({ kind: "network", id })
const tab = (id: string, flags: Partial<Tab> = {}): Tab => ({
  ref: ref(id),
  pinned: false,
  byAssistant: false,
  ...flags,
})
const group = (size: number, tabs: (string | Tab)[], active = 0): Group => ({
  id: "",
  size,
  tabs: tabs.map((t) => (typeof t === "string" ? tab(t) : t)),
  active,
})
const row = (...groups: Group[]): Layout => normalize({ groups })
const ids = (g: Group) => g.tabs.map((t) => t.ref.id)
const shown = (g: Group) => g.tabs[g.active]?.ref.id
const idle = { isDirty: () => false }
const add = (
  id: string,
  slot: "main" | "side" = "main",
  anchor: string | null = null,
): Adds[0] => ({
  surface: ref(id),
  slot,
  anchor: anchor ? ref(anchor) : null,
})

describe("applyAdds", () => {
  it("opens a main add in the widest non-pinned group, shown, flagged, and focuses it", () => {
    const present = row(group(30, [tab("p", { pinned: true })]), group(20, ["a"]), group(50, ["b"]))
    const out = applyAdds(present, [add("x")], idle)
    const g = out.layout.groups[2]
    expect(ids(g)).toEqual(["b", "x"])
    expect(shown(g)).toBe("x")
    expect(g.tabs[1].byAssistant).toBe(true)
    expect(out.focusGroupId).toBe(g.id)
  })

  it("puts a side add in the existing second group", () => {
    const present = row(group(70, ["a"]), group(30, ["b"]))
    const out = applyAdds(present, [add("x", "side")], idle)
    expect(ids(out.layout.groups[1])).toEqual(["b", "x"])
    expect(out.focusGroupId).toBe("g2")
  })

  it("puts a side add in main when there is one group", () => {
    const out = applyAdds(row(group(100, ["a"])), [add("x", "side")], idle)
    expect(out.layout.groups).toHaveLength(1)
    expect(ids(out.layout.groups[0])).toEqual(["a", "x"])
  })

  it("prefers the group holding the anchor", () => {
    const present = row(group(70, ["a"]), group(30, ["b"]))
    const out = applyAdds(present, [add("x", "main", "b")], idle)
    expect(ids(out.layout.groups[1])).toEqual(["b", "x"])
  })

  it("never raises the group count past what was there", () => {
    const present = row(group(34, ["a"]), group(33, ["b"]), group(33, ["c"]))
    const out = applyAdds(present, [add("x"), add("y", "side"), add("z", "side")], idle)
    expect(out.layout.groups).toHaveLength(3)
  })

  it("opens the first group of an empty stage", () => {
    const out = applyAdds({ groups: [] }, [add("x"), add("y", "side")], idle)
    expect(out.layout.groups).toHaveLength(1)
    expect(ids(out.layout.groups[0])).toEqual(["x", "y"])
    expect(out.focusGroupId).toBe("g1")
  })

  it("activates a surface already on the stage in place, even pinned", () => {
    const present = row(group(50, [tab("a", { pinned: true }), "c"], 1), group(50, ["b"]))
    const out = applyAdds(present, [add("a", "side")], idle)
    expect(out.layout.groups.map(ids)).toEqual([["a", "c"], ["b"]])
    expect(shown(out.layout.groups[0])).toBe("a")
    expect(out.focusGroupId).toBe("g1")
  })

  it("focuses the group main lands in, past a pinned group", () => {
    const present = row(group(20, [tab("p", { pinned: true })]), group(80, ["a"]))
    expect(applyAdds(present, [add("x")], idle).focusGroupId).toBe("g2")
  })

  it("trims the oldest unpinned assistant tab when a group passes 5", () => {
    const by = (id: string) => tab(id, { byAssistant: true })
    const present = row(group(100, [tab("a"), by("b"), by("c"), by("d"), by("e")]))
    const out = applyAdds(present, [add("f")], idle)
    expect(ids(out.layout.groups[0])).toEqual(["a", "c", "d", "e", "f"])
  })
})
