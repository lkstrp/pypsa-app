import { afterEach, beforeEach, expect, it, vi } from "vitest"
import "../kinds"
import type { LayoutPart } from "@/lib/api/types"
import { createHistory } from "../layout/history"
import { listPanes, refKey } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { markInteraction } from "../stage/in-use"
import { LAYOUT_APPLIED_KEY, layoutCallbacks, resetController } from "./controller"
import { getPending } from "./pending"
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
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  resetController()
  delete (document as { startViewTransition?: unknown }).startViewTransition
})

it("keeps a layout pending when the deferred write finds the project switched", () => {
  localStorage.setItem(LAYOUT_APPLIED_KEY, JSON.stringify({ s1: "" }))
  let deferred: (() => void) | null = null
  Object.assign(document, {
    startViewTransition: (cb: () => void) => {
      deferred = cb
    },
  })
  layoutCallbacks("p1", "s1").onLayout(replace("b", "c"), "k1:0")
  useLayoutStore.setState({ activeProjectId: "other" })
  deferred!()
  useLayoutStore.setState({ activeProjectId: "p1" })
  expect(shown()).toEqual(["network:c"])
  expect(getPending("p1")?.key).toBe("k1:0")
})
