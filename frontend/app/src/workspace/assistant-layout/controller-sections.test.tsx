/** A step's section and item reach the tab through the controller, and the ledger keeps the switch. */
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import "../kinds"
import type { LayoutPart } from "@/lib/api/types"
import { requestFocus } from "../focus"
import { createHistory } from "../layout/history"
import { refKey } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { TURNS_KEY, layoutCallbacks, resetController, turnLedger } from "./controller"

vi.mock("../focus", async (orig) => {
  const actual = await orig<typeof import("../focus")>()
  return { ...actual, requestFocus: vi.fn(actual.requestFocus) }
})

const A = { kind: "network" as const, id: "a.nc" }
const KEY = refKey(A)
const tab = (pinned: boolean) => ({ ref: A, pinned, byAssistant: false })
const show = (section?: string, item?: string, id = A.id): LayoutPart => ({
  type: "layout",
  layout: { type: "pane", active: 0, tabs: [{ kind: "network", id }] },
  adds: [{ surface: { kind: "network", id }, slot: "main", anchor: null, section, item }],
  lines: ["Changed the stage"],
})
const slice = () => useLayoutStore.getState().projects.p1
const fields = () => slice().viewState[KEY]?.fields
const marks = () => slice().history.past.filter((e) => e.kind === "turn").length

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem(TURNS_KEY, JSON.stringify({ s1: {} }))
  resetController()
  resetLayoutStore()
  vi.mocked(requestFocus).mockClear()
  useLayoutStore.setState({
    activeProjectId: "p1",
    projects: {
      p1: {
        history: createHistory({ groups: [{ id: "g1", size: 100, active: 0, tabs: [tab(true)] }] }),
        focusedGroupId: "g1",
        viewState: { [KEY]: { fields: { section: "map" }, scratch: {} } },
        dirty: {},
        recent: [],
      },
    },
  })
})
afterEach(() => {
  resetController()
})

it("switches the section of a pinned open tab, asks for one focus and keeps the tabs", () => {
  layoutCallbacks("p1", "s1").onLayoutPart("m1", show("results", "f1"))
  expect(fields()).toEqual({ item: "f1" })
  expect(requestFocus).toHaveBeenCalledTimes(1)
  const group = slice().history.present.groups[0]
  expect(group.tabs.map((t) => [refKey(t.ref), t.pinned])).toEqual([[KEY, true]])
  expect(turnLedger("s1", "m1")?.sections).toEqual([
    { ref: A, before: { section: "map" }, after: { item: "f1" } },
  ])
  expect(marks()).toBe(1)
})

it("focuses once when the same cumulative part arrives twice", () => {
  const cb = layoutCallbacks("p1", "s1")
  cb.onLayoutPart("m1", show("results", "f1"))
  cb.onLayoutPart("m1", show("results", "f1"))
  expect(requestFocus).toHaveBeenCalledTimes(1)
})

it("leaves no undo mark for a step that changes neither layout nor section", () => {
  layoutCallbacks("p1", "s1").onLayoutPart("m1", show("map"))
  expect(marks()).toBe(0)
  expect(turnLedger("s1", "m1")?.applied).toBe(1)
  expect(turnLedger("s1", "m1")?.sections).toEqual([])
})

it("keeps the first before and the last after of a tab over several steps", () => {
  const cb = layoutCallbacks("p1", "s1")
  const part = show("results", "f1")
  part.adds.push({ ...part.adds[0], section: "tables", item: undefined })
  cb.onLayoutPart("m1", part)
  expect(turnLedger("s1", "m1")?.sections).toEqual([
    { ref: A, before: { section: "map" }, after: { section: "tables" } },
  ])
})

it("applies the steps of a project off screen when it opens", () => {
  useLayoutStore.setState({ activeProjectId: "other" })
  layoutCallbacks("p1", "s1").onLayoutPart("m1", show("results", "f1"))
  expect(fields()).toEqual({ section: "map" })
  useLayoutStore.getState().setActiveProject("p1")
  expect(fields()).toEqual({ item: "f1" })
  expect(requestFocus).toHaveBeenCalledTimes(1)
})
