import { afterEach, beforeEach, expect, it, vi } from "vitest"
import "../kinds"
import type { LayoutPart } from "@/lib/api/types"
import { createHistory } from "../layout/history"
import { refKey } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { TURNS_KEY, layoutCallbacks, resetController } from "./controller"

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
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  resetController()
  delete (document as { startViewTransition?: unknown }).startViewTransition
})

it("applies a layout for an inactive project when it is switched to", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  useLayoutStore.setState({ activeProjectId: "other" })
  layoutCallbacks("p1", "s1").onLayoutPart("k1", replace("b"))
  expect(shown()).toEqual(["network:c"])
  useLayoutStore.getState().setActiveProject("p1")
  expect(shown()).toEqual(["network:b"])
})

it("applies on return when the project was switched away mid-transition", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  let deferred: (() => void) | null = null
  Object.assign(document, {
    startViewTransition: (cb: () => void) => {
      deferred = cb
    },
  })
  layoutCallbacks("p1", "s1").onLayoutPart("k1", replace("b"))
  useLayoutStore.setState({ activeProjectId: "other" })
  deferred!()
  expect(shown()).toEqual(["network:c"])
  delete (document as { startViewTransition?: unknown }).startViewTransition
  useLayoutStore.getState().setActiveProject("p1")
  expect(shown()).toEqual(["network:b"])
})

it("keeps every step of two turns for an inactive project and applies them in order", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  useLayoutStore.setState({ activeProjectId: "other" })
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayoutPart("k1", replace("b"))
  cb.onLayoutPart("k2", replace("d"))
  useLayoutStore.getState().setActiveProject("p1")
  const tabs = useLayoutStore.getState().projects.p1.history.present.groups[0].tabs
  expect(tabs.map((t) => refKey(t.ref))).toEqual(["network:c", "network:b", "network:d"])
})
