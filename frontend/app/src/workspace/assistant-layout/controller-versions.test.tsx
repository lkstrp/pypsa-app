import { afterEach, beforeEach, expect, it } from "vitest"
import "../kinds"
import type { LayoutPart } from "@/lib/api/types"
import { createHistory } from "../layout/history"
import { refKey } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { LAYOUT_APPLIED_KEY, layoutCallbacks, resetController } from "./controller"

const tab = (id: string) => ({
  ref: { kind: "network" as const, id },
  pinned: false,
  byAssistant: false,
})
const replace = (to: string): LayoutPart => ({
  type: "layout",
  layout: {
    type: "pane",
    active: 0,
    tabs: [{ kind: "network", id: to }],
  },
  adds: [{ surface: { kind: "network", id: to }, slot: "main", anchor: null }],
  lines: ["Changed the stage"],
})
const shown = () =>
  useLayoutStore
    .getState()
    .projects.p1.history.present.groups.map((p) => refKey(p.tabs[p.active].ref))

beforeEach(() => {
  localStorage.clear()
  resetController()
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        history: createHistory({ groups: [{ id: "g1", size: 100, active: 0, tabs: [tab("c")] }] }),
        focusedGroupId: "g1",
        viewState: {},
        dirty: {},
        recent: [],
      },
    },
  })
})
afterEach(() => resetController())

it("does not re-apply an older version's layout on reconnect after a version switch", () => {
  // m1 then m2 applied. The user switches to version m1 and reconnects.
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: ["m1:0", "m2:0"] }))
  layoutCallbacks("p1", "s1").onLayoutSnapshot({
    part: replace("b"),
    key: "m1:0",
    complete: true,
  })
  expect(shown()).toEqual(["network:c"])
})

it("marks an older layout handled when a newer turn's layout is written", () => {
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: [] }))
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayout(replace("b"), "m1:0")
  cb.onLayout(replace("d"), "m2:0")
  expect(shown()).toEqual(["network:d"])
  cb.onLayoutSnapshot({ part: replace("b"), key: "m1:0", complete: true })
  expect(shown()).toEqual(["network:d"])
})
