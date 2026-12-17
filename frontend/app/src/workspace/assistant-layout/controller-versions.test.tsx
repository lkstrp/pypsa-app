import { afterEach, beforeEach, expect, it } from "vitest"
import "../kinds"
import type { LayoutPart } from "@/lib/api/types"
import { createHistory } from "../layout/history"
import { listPanes, refKey } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { markInteraction } from "../stage/in-use"
import { LAYOUT_APPLIED_KEY, layoutCallbacks, resetController } from "./controller"
import { useAssistantPrefs } from "./prefs"

const tab = (id: string) => ({
  ref: { kind: "network" as const, id },
  pinned: false,
  byAssistant: false,
})
const replace = (to: string, from: string): LayoutPart => ({
  type: "layout",
  layout: {
    type: "pane",
    active: 0,
    tabs: [{ kind: "network", id: to }],
    continues: { kind: "network", id: from },
  },
  adds: null,
  lines: ["Changed the stage"],
})
const shown = () =>
  listPanes(useLayoutStore.getState().projects.p1.history.present).map((p) =>
    refKey(p.tabs[p.active].ref),
  )

beforeEach(() => {
  localStorage.clear()
  resetController()
  resetLayoutStore()
  useAssistantPrefs.setState({ arrange: true })
  useLayoutStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        history: createHistory({ root: { type: "pane", id: "p1", active: 0, tabs: [tab("c")] } }),
        lastPaneId: "p1",
        viewState: {},
        dirty: {},
        recent: [],
      },
    },
  })
  markInteraction("p1", "p1", 0)
})
afterEach(() => resetController())

it("does not re-apply an older version's layout on reconnect after a version switch", () => {
  // m1 then m2 applied. The user switches to version m1 and reconnects.
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: ["m1:0", "m2:0"] }))
  layoutCallbacks("p1", "s1").onLayoutSnapshot({
    part: replace("b", "c"),
    key: "m1:0",
    complete: true,
  })
  expect(shown()).toEqual(["network:c"])
})

it("marks a held layout handled when a newer turn replaces it while paused", () => {
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: [] }))
  markInteraction("p1", "p1")
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayout(replace("b", "c"), "m1:0")
  useAssistantPrefs.setState({ arrange: false })
  cb.onLayout(replace("d", "c"), "m2:0")
  useAssistantPrefs.setState({ arrange: true })
  markInteraction("p1", "p1", 0)
  // The user switches back to version m1 and the stream reconnects.
  cb.onLayoutSnapshot({ part: replace("b", "c"), key: "m1:0", complete: true })
  expect(shown()).toEqual(["network:c"])
})

it("marks a held layout handled when a newer turn's layout is written", () => {
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: [] }))
  markInteraction("p1", "p1")
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayout(replace("b", "c"), "m1:0")
  markInteraction("p1", "p1", 0)
  cb.onLayout(replace("d", "c"), "m2:0")
  expect(shown()).toEqual(["network:d"])
  cb.onLayoutSnapshot({ part: replace("b", "c"), key: "m1:0", complete: true })
  expect(shown()).toEqual(["network:d"])
})
