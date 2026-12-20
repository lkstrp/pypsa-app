import { describe, expect, it } from "vitest"
import "../kinds"
import { parseStoredWorkspace } from "./persistence"

const tab = (id: string, extra = {}) => ({ ref: { kind: "map", id }, ...extra })
const layoutOf = (layout: unknown) =>
  parseStoredWorkspace({ projects: { p1: { layout } } }).projects.p1.layout

describe("parseStoredWorkspace layout", () => {
  it("reads stored groups tab by tab and keeps flags", () => {
    const l = layoutOf({
      groups: [
        { id: "g1", tabs: [tab("a", { pinned: true }), tab("b")], active: 1, size: 60 },
        { id: "g2", tabs: [tab("c", { byAssistant: true })], active: 0, size: 40 },
      ],
    })
    expect(l.groups.map((g) => [g.id, g.size, g.active])).toEqual([
      ["g1", 60, 1],
      ["g2", 40, 0],
    ])
    expect(l.groups[0].tabs[0]).toMatchObject({ pinned: true, byAssistant: false })
    expect(l.groups[1].tabs[0]).toMatchObject({ pinned: false, byAssistant: true })
  })

  it("loads a stored legacy tree as groups", () => {
    const pane = (id: string, tabs: unknown[]) => ({ type: "pane", id, tabs, active: 0 })
    const l = layoutOf({
      root: {
        type: "split",
        id: "s1",
        dir: "h",
        children: [
          { node: pane("p1", [tab("a")]), size: 60 },
          { node: pane("p2", [tab("b")]), size: 40 },
        ],
      },
    })
    expect(l.groups.map((g) => [g.id, g.size, g.tabs.map((t) => t.ref.id)])).toEqual([
      ["g1", 60, ["a"]],
      ["g2", 40, ["b"]],
    ])
  })

  it.each([
    ["a malformed tree", { root: { type: "pane", tabs: "x" } }],
    ["a malformed group", { groups: [{ id: "g1", tabs: "x", active: 0, size: 100 }] }],
    ["a group without a size", { groups: [{ id: "g1", tabs: [tab("a")], active: 0 }] }],
    [
      "a group with a non-finite size",
      { groups: [{ id: "g1", tabs: [tab("a")], active: 0, size: Infinity }] },
    ],
    ["a non-object", 7],
    ["nothing", undefined],
  ])("gives the empty layout for %s", (_n, raw) => {
    expect(layoutOf(raw)).toEqual({ groups: [] })
  })
})
