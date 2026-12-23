import { afterEach, beforeEach, expect, it } from "vitest"
import "../kinds"
import type { AgentSessionView, LayoutPart } from "@/lib/api/types"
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
/** A session view whose newest active assistant message is `id` with this layout. */
const viewOf = (id: string, part: LayoutPart): AgentSessionView => ({
  id: "s1",
  project_id: "p1",
  name: "Session",
  node_models: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "0",
  study: false,
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  monitors: [],
  messages: [
    {
      id,
      role: "assistant",
      active: true,
      status: "complete",
      parts: { version: 1, parts: [part] },
      parts_seq: "0",
      created_at: "2026-01-01T00:00:00Z",
    },
  ],
})
const applied = {
  applied: 1,
  opened: [],
  closed: [],
  activeBefore: [],
  shownAfter: [],
  sections: [],
}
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
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: { m1: applied, m2: applied } }))
  layoutCallbacks("p1", "s1").onLayoutSnapshot(viewOf("m1", replace("b")))
  expect(shown()).toEqual(["network:c"])
})

it("applies an older message's steps once, even when a newer turn wrote after them", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayoutPart("m1", replace("b"))
  cb.onLayoutPart("m2", replace("d"))
  expect(shown()).toEqual(["network:d"])
  cb.onLayoutSnapshot(viewOf("m1", replace("b")))
  expect(shown()).toEqual(["network:d"])
})

it("seeds an older attempt without a ledger as applied instead of replaying it", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  const older = viewOf("m1", replace("b"))
  older.messages = older.messages?.map((m) => ({ ...m, version_count: 2, version_index: 1 }))
  layoutCallbacks("p1", "s1").onLayoutSnapshot(older)

  expect(shown()).toEqual(["network:c"])
  expect(JSON.parse(localStorage.getItem(TURNS_KEY) ?? "{}").s1.m1.applied).toBe(1)
})

it("still applies a newest version that settled while the browser was away", () => {
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  const newest = viewOf("m2", replace("b"))
  newest.messages = newest.messages?.map((m) => ({ ...m, version_count: 2, version_index: 2 }))
  layoutCallbacks("p1", "s1").onLayoutSnapshot(newest)

  expect(shown()).toEqual(["network:b"])
})
