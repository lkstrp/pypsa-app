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

  it("cuts a stored layout to 50 tabs, also when the cut removes the active tab", () => {
    const tabs = (from: number, n: number) =>
      Array.from({ length: n }, (_, i) => tab(`${from + i}`))
    const l = layoutOf({
      groups: [
        { id: "g1", tabs: tabs(0, 40), active: 0, size: 50 },
        { id: "g2", tabs: tabs(40, 20), active: 19, size: 50 },
      ],
    })
    expect(l.groups.map((g) => [g.tabs.length, g.active])).toEqual([
      [40, 0],
      [10, 9],
    ])
  })

  it("loads a stored layout of 150 one-tab groups", () => {
    const groups = Array.from({ length: 150 }, (_, i) => ({
      id: `g${i}`,
      tabs: [tab(`${i}`)],
      active: 0,
      size: 1,
    }))
    const l = layoutOf({ groups })
    expect(l.groups.map((g) => g.tabs[0].ref.id)).toEqual(
      Array.from({ length: 50 }, (_, i) => `${i}`),
    )
  })

  it.each([
    ["a stored tree", { root: { type: "pane", id: "p1", tabs: [tab("a")], active: 0 } }],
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

describe("parseStoredWorkspace retired panels", () => {
  const stored = (kind: string, id = "") => ({ ref: { kind, id } })
  const compare = stored("compare", "library:|network:a")

  it("drops them from a stored layout and the recent list", () => {
    const { layout, recent } = parseStoredWorkspace({
      projects: {
        p1: {
          layout: {
            groups: [
              { tabs: [stored("library")], active: 0, size: 30 },
              { tabs: [stored("activity"), compare, tab("a")], active: 2, size: 70 },
            ],
          },
          recent: [stored("library").ref, compare.ref, tab("a").ref, stored("activity").ref],
        },
      },
    }).projects.p1
    expect(layout.groups.map((g) => [g.size, g.active, g.tabs.map((t) => t.ref.id)])).toEqual([
      [100, 0, ["a"]],
    ])
    expect(recent).toEqual([tab("a").ref])
  })
})
