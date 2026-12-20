import { afterEach, describe, expect, it } from "vitest"
import "../kinds"
import { createHistory } from "../layout/history"
import type { Layout, SurfaceRef } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { viewContext } from "../view-context"
import { focusedReportId, fromWireLayout, fromWireSurface, toWireSurface } from "./wire"

const P = "p1"
const REPORT = "11111111-1111-4111-8111-111111111111"
const tab = (
  kind: string,
  id: string,
  flags: { pinned?: boolean; byAssistant?: boolean } = {},
) => ({
  ref: { kind, id },
  pinned: flags.pinned ?? false,
  byAssistant: flags.byAssistant ?? false,
})

/** Put a layout on the project's stage with one group focused. */
function seedLayout(layout: Layout, focusedGroupId: string) {
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: P,
    projects: {
      [P]: { history: createHistory(layout), focusedGroupId, viewState: {}, dirty: {}, recent: [] },
    },
  })
}

afterEach(() => {
  resetLayoutStore()
})

const threeGroups = (): Layout => ({
  groups: [
    { id: "g1", size: 50, active: 0, tabs: [tab("map", "m1")] },
    { id: "g2", size: 30, active: 0, tabs: [tab("home", "")] },
    {
      id: "g3",
      size: 20,
      active: 1,
      tabs: [tab("library", ""), tab("report", REPORT, { pinned: true, byAssistant: true })],
    },
  ],
})

const wirePane = (active: number, tabs: object[]) => ({ type: "pane", active, tabs })
const wireTab = (kind: string, id: string, pinned = false, by_assistant = false) => ({
  kind,
  id,
  pinned,
  by_assistant,
})

describe("viewContext", () => {
  it("sends one pane per group as an h split, with sizes, active index and flags", () => {
    seedLayout(threeGroups(), "g3")
    expect(viewContext(P)).toEqual({
      focused: 3,
      stage: {
        type: "split",
        dir: "h",
        children: [
          { size: 50, node: wirePane(0, [wireTab("map", "m1")]) },
          { size: 30, node: wirePane(0, [wireTab("home", "")]) },
          {
            size: 20,
            node: wirePane(1, [wireTab("library", ""), wireTab("report", REPORT, true, true)]),
          },
        ],
      },
    })
  })

  it("sends a single group as a bare pane", () => {
    seedLayout({ groups: [{ id: "g1", size: 100, active: 0, tabs: [tab("map", "m1")] }] }, "g1")
    expect(viewContext(P)).toEqual({
      focused: 1,
      stage: wirePane(0, [wireTab("map", "m1")]),
    })
  })

  it("sends an empty stage for a project without a layout slice", () => {
    expect(viewContext(P)).toEqual({ stage: null, focused: null })
  })

  it("leaves out unresolvable tabs and the groups they empty, keeping the focus position", () => {
    seedLayout(
      {
        groups: [
          { id: "g1", size: 50, active: 0, tabs: [tab("mystery", "x")] },
          { id: "g2", size: 25, active: 1, tabs: [tab("map", "m1"), tab("mystery", "y")] },
          { id: "g3", size: 25, active: 0, tabs: [tab("home", "")] },
        ],
      },
      "g3",
    )
    const ctx = viewContext(P)
    expect(ctx.focused).toBe(2)
    expect(ctx.stage).toEqual({
      type: "split",
      dir: "h",
      children: [
        { size: 50, node: wirePane(0, [wireTab("map", "m1")]) },
        { size: 50, node: wirePane(0, [wireTab("home", "")]) },
      ],
    })
  })
})

describe("focusedReportId", () => {
  it("is the focused group's active report, else null", () => {
    seedLayout(threeGroups(), "g3")
    expect(focusedReportId(P)).toBe(REPORT)
    seedLayout(threeGroups(), "g1")
    expect(focusedReportId(P)).toBeNull()
  })
})

describe("wire surfaces", () => {
  it("round-trips a network path with slashes and spaces through the encoded ref", () => {
    const ref: SurfaceRef = fromWireSurface({ kind: "network", id: "my runs/case 1.nc" }, P)!
    expect(ref.kind).toBe("network")
    expect(ref.id).not.toBe("my runs/case 1.nc")
    expect(ref.id).not.toContain(" ")
    expect(toWireSurface(ref, P)).toEqual({ kind: "network", id: "my runs/case 1.nc" })
  })

  it("round-trips every kind and drops an unknown one", () => {
    for (const s of [
      { kind: "report", id: REPORT },
      { kind: "run", id: "u1" },
      { kind: "inputs", id: "run 7" },
      { kind: "map", id: "m1" },
    ])
      expect(toWireSurface(fromWireSurface(s, P)!, P)).toEqual(s)
    expect(fromWireSurface({ kind: "home", id: "echo" }, P)).toEqual(
      fromWireSurface({ kind: "home", id: "" }, P),
    )
    expect(fromWireSurface({ kind: "mystery", id: "x" }, P)).toBeNull()
    expect(toWireSurface({ kind: "mystery", id: "x" }, P)).toBeNull()
  })
})

describe("fromWireLayout", () => {
  const pane = (ids: string[], active = 0) => ({
    type: "pane" as const,
    active,
    tabs: ids.map((id) => ({ kind: "network", id })),
  })

  it("flattens a split into groups and drops tabs that do not decode, with the groups they empty", () => {
    const unmapped: string[] = []
    const layout = fromWireLayout(
      {
        type: "split",
        dir: "h",
        children: [
          {
            size: 70,
            node: {
              type: "pane",
              active: 1,
              tabs: [
                { kind: "mystery", id: "x" },
                { kind: "network", id: "a b.nc" },
              ],
            },
          },
          {
            size: 30,
            node: { type: "pane", active: 0, tabs: [{ kind: "mystery", id: "y" }] },
          },
        ],
      },
      P,
      (k) => unmapped.push(k),
    )
    expect(layout.groups).toHaveLength(1)
    expect(layout.groups[0]).toMatchObject({ id: "g1", active: 0, size: 100 })
    expect(unmapped).toEqual(["mystery", "mystery"])
  })

  it("folds a nested tree to groups of one row", () => {
    const layout = fromWireLayout(
      {
        type: "split",
        dir: "h",
        children: [
          { size: 50, node: pane(["a"]) },
          {
            size: 50,
            node: {
              type: "split",
              dir: "v",
              children: [
                { size: 50, node: pane(["b"]) },
                { size: 50, node: pane(["c"]) },
              ],
            },
          },
        ],
      },
      P,
    )
    expect(layout.groups.map((g) => g.tabs.map((t) => t.ref.id))).toEqual([["a"], ["b", "c"]])
  })
})
