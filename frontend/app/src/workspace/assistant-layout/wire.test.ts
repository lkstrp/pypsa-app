import { afterEach, describe, expect, it } from "vitest"
import "../kinds"
import { createHistory } from "../layout/history"
import type { Layout, SurfaceRef } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { viewContext } from "../view-context"
import { useAssistantPrefs } from "./prefs"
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

/** Put a layout on the project's stage, the last pane being the focused one. */
function seedLayout(layout: Layout, lastPaneId: string) {
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: P,
    projects: {
      [P]: { history: createHistory(layout), lastPaneId, viewState: {}, dirty: {}, recent: [] },
    },
  })
}

afterEach(() => {
  resetLayoutStore()
  useAssistantPrefs.setState({ arrange: true })
})

const threePanes = (): Layout => ({
  root: {
    type: "split",
    id: "s1",
    dir: "h",
    children: [
      { size: 60, node: { type: "pane", id: "p1", active: 0, tabs: [tab("map", "m1")] } },
      {
        size: 40,
        node: {
          type: "split",
          id: "s2",
          dir: "v",
          children: [
            { size: 50, node: { type: "pane", id: "p2", active: 0, tabs: [tab("home", "")] } },
            {
              size: 50,
              node: {
                type: "pane",
                id: "p3",
                active: 1,
                tabs: [
                  tab("library", ""),
                  tab("report", REPORT, { pinned: true, byAssistant: true }),
                ],
              },
            },
          ],
        },
      },
    ],
  },
})

describe("viewContext", () => {
  it("sends the whole tree with positions, sizes, active index and flags", () => {
    seedLayout(threePanes(), "p3")
    expect(viewContext(P)).toEqual({
      arrange: true,
      focused: 3,
      stage: {
        type: "split",
        dir: "h",
        children: [
          {
            size: 60,
            node: {
              type: "pane",
              active: 0,
              tabs: [{ kind: "map", id: "m1", pinned: false, by_assistant: false }],
            },
          },
          {
            size: 40,
            node: {
              type: "split",
              dir: "v",
              children: [
                {
                  size: 50,
                  node: {
                    type: "pane",
                    active: 0,
                    tabs: [{ kind: "home", id: "", pinned: false, by_assistant: false }],
                  },
                },
                {
                  size: 50,
                  node: {
                    type: "pane",
                    active: 1,
                    tabs: [
                      { kind: "library", id: "", pinned: false, by_assistant: false },
                      { kind: "report", id: REPORT, pinned: true, by_assistant: true },
                    ],
                  },
                },
              ],
            },
          },
        ],
      },
    })
  })

  it("sends arrange false while the preference is paused", () => {
    seedLayout(threePanes(), "p1")
    useAssistantPrefs.getState().setArrange(false)
    expect(viewContext(P).arrange).toBe(false)
  })

  it("sends no stage for a project without tabs", () => {
    expect(viewContext(P)).toEqual({ arrange: true, focused: null, stage: null })
  })

  it("leaves out unresolvable tabs and the panes they empty, keeping the focus position", () => {
    const layout: Layout = {
      root: {
        type: "split",
        id: "s1",
        dir: "h",
        children: [
          { size: 50, node: { type: "pane", id: "p1", active: 0, tabs: [tab("mystery", "x")] } },
          {
            size: 25,
            node: {
              type: "pane",
              id: "p2",
              active: 1,
              tabs: [tab("map", "m1"), tab("mystery", "y")],
            },
          },
          { size: 25, node: { type: "pane", id: "p3", active: 0, tabs: [tab("home", "")] } },
        ],
      },
    }
    seedLayout(layout, "p3")
    const ctx = viewContext(P)
    expect(ctx.focused).toBe(2)
    expect(ctx.stage).toEqual({
      type: "split",
      dir: "h",
      children: [
        {
          size: 50,
          node: {
            type: "pane",
            active: 0,
            tabs: [{ kind: "map", id: "m1", pinned: false, by_assistant: false }],
          },
        },
        {
          size: 50,
          node: {
            type: "pane",
            active: 0,
            tabs: [{ kind: "home", id: "", pinned: false, by_assistant: false }],
          },
        },
      ],
    })
  })
})

describe("focusedReportId", () => {
  it("is the focused pane's active report, else null", () => {
    seedLayout(threePanes(), "p3")
    expect(focusedReportId(P)).toBe(REPORT)
    seedLayout(threePanes(), "p1")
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
  it("renumbers ids, maps continues per pane and drops tabs that do not decode", () => {
    const { layout, continues } = fromWireLayout(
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
              continues: { kind: "map", id: "m1" },
            },
          },
          {
            size: 30,
            node: { type: "pane", active: 0, tabs: [{ kind: "mystery", id: "y" }] },
          },
        ],
      },
      P,
    )
    // The second pane empties and goes, which leaves the first pane as root.
    expect(layout.root).toMatchObject({ type: "pane", id: "p1", active: 0 })
    expect(continues).toEqual({ p1: fromWireSurface({ kind: "map", id: "m1" }, P) })
  })
})
