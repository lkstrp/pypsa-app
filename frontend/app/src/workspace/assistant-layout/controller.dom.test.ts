/** The controller on its own: layout parts and snapshots in, the stage and the turn's ledger out. The stream in front of it is `live.test.tsx`. */
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest"
import { ME } from "@/test/query-harness"
import "../kinds"
import type {
  AgentMessageResponse,
  AgentSessionView,
  LayoutNode,
  LayoutPart,
} from "@/lib/api/types"
import { requestFocus } from "../focus"
import type { TabDescriptor } from "../kinds"
import { revertTurn } from "../layout/assistant"
import { createHistory } from "../layout/history"
import { refKey, type Layout, type SurfaceRef } from "../layout/model"
import { refOf, useLayoutStore } from "../layout/store"
import { itemDesc, resetLayoutStore } from "../layout/test-support"
import { openItemTab } from "../actions"
import { TURNS_KEY, layoutCallbacks, resetController, turnLedger, watchSession } from "./controller"
import { bindUser } from "@/lib/user-storage"

vi.mock("../focus", async (orig) => {
  const actual = await orig<typeof import("../focus")>()
  return { ...actual, requestFocus: vi.fn(actual.requestFocus) }
})

const SESSION = "s1"
const PROJECT = "p1"

const net = (id: string): SurfaceRef => ({ kind: "network", id })
const tab = (id: string, flags: { pinned?: boolean; byAssistant?: boolean } = {}) => ({
  ref: net(id),
  pinned: flags.pinned ?? false,
  byAssistant: flags.byAssistant ?? false,
})
const placed = (...ids: string[]) => ids.map((id) => tab(id, { byAssistant: true }))

type Add = LayoutPart["adds"][number]
const add = (id: string, over: Partial<Add> = {}): Add => ({
  surface: net(id),
  slot: "main",
  anchor: null,
  ...over,
})
const paneOf = (adds: Add[]): LayoutNode => ({
  type: "pane",
  active: 0,
  tabs: adds.map((a) => a.surface),
})
/** The cumulative part of a turn that made `adds`. */
const part = (...adds: Add[]): LayoutPart => ({
  type: "layout",
  layout: paneOf(adds),
  adds,
})

const row = (
  id: string,
  layout: LayoutPart | null,
  over: Partial<AgentMessageResponse> = {},
): AgentMessageResponse => ({
  id,
  role: "assistant",
  active: true,
  status: "complete",
  // The layout is rarely the last part, the reply's text follows it.
  parts: { version: 1, parts: [...(layout ? [layout] : []), { type: "text", text: "Done." }] },
  parts_seq: "0",
  created_at: "2026-01-01T00:00:00Z",
  ...over,
})
const view = (...messages: AgentMessageResponse[]): AgentSessionView => ({
  id: SESSION,
  project_id: PROJECT,
  name: "Session",
  node_models: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "0",
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  monitors: [],
  messages,
})

function seedStage(groups: Layout["groups"], dirty: Record<string, true> = {}) {
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        history: createHistory({ groups }),
        focusedGroupId: "g1",
        viewState: {},
        dirty,
        recent: [],
        beforeFold: null,
      },
    },
  })
}
const one = (tabs = [tab("a")], active = 0) => [{ id: "g1", size: 100, active, tabs }]

const store = () => useLayoutStore.getState()
const slice = () => store().projects[PROJECT]
const tabs = () => slice().history.present.groups.map((g) => g.tabs.map((t) => t.ref.id).join(","))
const marks = () => slice().history.past.filter((e) => e.kind === "turn").length
const ledgers = () => JSON.parse(localStorage.getItem(`${TURNS_KEY}:${ME.id}`) ?? "{}")[SESSION]
/** The ledger of a turn that applied `n` steps and nothing else. */
const applied = (n: number) => ({
  applied: n,
  opened: [],
  closed: [],
  activeBefore: [],
  shownAfter: [],
  sections: [],
})
/** What this browser knows of the session: null when it never watched it. */
const watched = (turns: Record<string, unknown> | null) =>
  localStorage.setItem(`${TURNS_KEY}:${ME.id}`, JSON.stringify(turns ? { [SESSION]: turns } : {}))

const send = (messageId: string, ...adds: Add[]) =>
  layoutCallbacks(PROJECT, SESSION).onLayoutPart(messageId, part(...adds))
const snapshot = (...messages: AgentMessageResponse[]) =>
  layoutCallbacks(PROJECT, SESSION).onLayoutSnapshot(view(...messages))

let warn: MockInstance<typeof console.warn>
const warnings = () => warn.mock.calls.map((c) => String(c[0]))

beforeEach(() => {
  localStorage.clear()
  bindUser(ME.id)
  resetController()
  seedStage(one())
  watched({})
  vi.mocked(requestFocus).mockClear()
  warn = vi.spyOn(console, "warn").mockImplementation(() => {})
})
afterEach(() => {
  resetController()
  resetLayoutStore()
  delete (document as { startViewTransition?: unknown }).startViewTransition
})

/** Holds every view transition until `run`. */
function holdTransitions() {
  const held: (() => void)[] = []
  Object.assign(document, { startViewTransition: (cb: () => void) => held.push(cb) })
  return { held, run: () => held.splice(0).forEach((cb) => cb()) }
}

describe("a turn's layout part", () => {
  it("lands at once as a turn mark, not a state step", () => {
    send("m1", add("b"))
    expect(tabs()).toEqual(["a,b"])
    expect(slice().history.past).toEqual([
      { kind: "turn", turn: { sessionId: SESSION, messageId: "m1" } },
    ])
    expect(ledgers().m1.applied).toBe(1)
  })

  it("does not land twice, also after the turn was undone", () => {
    send("m1", add("b"))
    store().revertAssistantTurn(PROJECT, "m1", { groups: one() }, [])
    send("m1", add("b"))
    expect(tabs()).toEqual(["a"])
    expect(warnings()).toEqual([])
  })

  it("records the shown tab only of the groups the turn touched", () => {
    const [left] = one()
    seedStage([
      { ...left, size: 50 },
      { id: "g2", size: 50, active: 0, tabs: [tab("x")] },
    ])
    send("m1", add("b"))
    expect(ledgers().m1.activeBefore).toEqual([net("a")])
  })

  it("records the tab a turn left shown when it only switched to an open tab", () => {
    seedStage(one([tab("a"), tab("b")]))
    send("m1", add("b"))
    expect(tabs()).toEqual(["a,b"])
    expect(slice().history.present.groups[0].active).toBe(1)
    expect(ledgers().m1).toMatchObject({
      opened: [],
      activeBefore: [net("a")],
      shownAfter: [net("b")],
    })
  })

  it("keeps a dirty assistant tab the tab cap would close", () => {
    seedStage(one(placed("a", "c", "d", "e", "f"), 4), { "network:a": true })
    send("m1", add("b"))
    // The oldest assistant tab is dirty, so the cap closes the next one instead.
    expect(tabs()).toEqual(["a,d,e,f,b"])
  })

  it("keeps an assistant compare whose half is dirty from the tab cap", () => {
    const half: TabDescriptor = { kind: "network", path: "a", projectId: PROJECT }
    const compare = refOf({
      kind: "compare",
      projectId: PROJECT,
      a: half,
      b: { ...half, path: "z" },
    })
    const compareTab = { ref: compare, pinned: false, byAssistant: true }
    seedStage(one([compareTab, ...placed("c", "d", "e", "f")], 4), { [refKey(refOf(half))]: true })
    send("m1", add("b"))
    expect(slice().history.present.groups[0].tabs[0].ref).toEqual(compare)
  })

  it("warns with the kinds of the adds it cannot map, once per layout, and lands the rest", () => {
    const bogus = (kind: string, id: string) => add(id, { surface: { kind, id } })
    send("m1", bogus("bogus", "x"), bogus("bogus", "y"), bogus("weird", "z"), add("b"))
    expect(tabs()).toEqual(["a,b"])
    expect(warnings()).toEqual([
      "Assistant layout m1 was not applied: unmappable-surface:bogus,weird",
    ])
  })
})

describe("steps that wait", () => {
  it("land in order when two turns queue behind one view transition", () => {
    const { held, run } = holdTransitions()
    send("m1", add("b"))
    send("m2", add("c"))
    expect(held).toHaveLength(1)
    run()
    expect(tabs()).toEqual(["a,b,c"])
    expect(ledgers().m1.applied).toBe(1)
    expect(ledgers().m2.applied).toBe(1)
  })

  it("keep a change the user made while the view transition was pending", () => {
    const { run } = holdTransitions()
    send("m1", add("b"))
    store().open({ kind: "network", path: "u", projectId: PROJECT })
    run()
    expect(tabs()).toEqual(["a,u,b"])
  })

  it("land on return when the project was switched away mid-transition", () => {
    const { run } = holdTransitions()
    send("m1", add("b"))
    useLayoutStore.setState({ activeProjectId: "other" })
    run()
    expect(tabs()).toEqual(["a"])
    delete (document as { startViewTransition?: unknown }).startViewTransition
    store().setActiveProject(PROJECT)
    expect(tabs()).toEqual(["a,b"])
  })

  it("keep every step of two turns for a project off screen, in order", () => {
    useLayoutStore.setState({ activeProjectId: "other" })
    send("m1", add("b"))
    send("m2", add("d"))
    expect(tabs()).toEqual(["a"])
    store().setActiveProject(PROJECT)
    expect(tabs()).toEqual(["a,b,d"])
  })
})

describe("a snapshot", () => {
  it("applies only the newest unapplied part", () => {
    watched({ m0: applied(1) })
    snapshot(row("m0", part(add("b"))), row("m1", part(add("c"))))
    expect(tabs()).toEqual(["a,c"])
    expect(marks()).toBe(1)
    expect(ledgers().m1.applied).toBe(1)
  })

  it("applies a complete layout of a session this browser started watching", () => {
    watched(null)
    watchSession(SESSION)
    snapshot(row("m1", part(add("b"))))
    expect(tabs()).toEqual(["a,b"])
    expect(warnings()).toEqual([])
  })

  it("only seeds the ledger of a session never watched, and warns of a complete layout", () => {
    watched(null)
    snapshot(row("m1", part(add("b"))))
    expect(tabs()).toEqual(["a"])
    expect(ledgers().m1.applied).toBe(1)
    expect(warnings()).toEqual(["Assistant layout m1 was not applied: unwatched-session"])
  })

  it("seeds every message of a session first seen after a turn failed, in silence", () => {
    watched(null)
    snapshot(row("m1", part(add("b"))), row("m2", part(add("c")), { status: "error" }))
    expect(tabs()).toEqual(["a"])
    expect(slice().history.past).toEqual([])
    expect(ledgers().m1.applied).toBe(1)
    expect(ledgers().m2.applied).toBe(1)
    expect(warnings()).toEqual([])
  })

  it("marks an unwatched session with no layout as seen, in silence", () => {
    watched(null)
    snapshot(row("m1", null))
    expect(tabs()).toEqual(["a"])
    expect(ledgers()).toEqual({})
    expect(warnings()).toEqual([])
  })

  it("replays nothing of a failed turn's kept steps on reconnect", () => {
    send("m1", add("b"))
    send("m2", add("c"))
    store().open({ kind: "network", path: "u", projectId: PROJECT })
    const before = slice()
    snapshot(row("m1", part(add("b"))), row("m2", part(add("c")), { status: "error" }))
    expect(slice()).toBe(before)
    expect(ledgers().m2.applied).toBe(1)
  })

  it("does not re-apply an older version's layout after a version switch", () => {
    // m1 then m2 applied. The user switches to version m1 and reconnects.
    watched({ m1: applied(1), m2: applied(1) })
    snapshot(row("m1", part(add("b"))))
    expect(tabs()).toEqual(["a"])
  })

  it("does not re-apply an older message's steps once a newer turn wrote after them", () => {
    send("m1", add("b"))
    send("m2", add("d"))
    const before = slice()
    snapshot(row("m1", part(add("b"))))
    expect(slice()).toBe(before)
  })

  it("seeds an older attempt without a ledger as applied instead of replaying it", () => {
    snapshot(row("m1", part(add("b")), { version_count: 2, version_index: 1 }))
    expect(tabs()).toEqual(["a"])
    expect(ledgers().m1.applied).toBe(1)
  })

  it("still applies a newest version that settled while the browser was away", () => {
    snapshot(row("m2", part(add("b")), { version_count: 2, version_index: 2 }))
    expect(tabs()).toEqual(["a,b"])
  })
})

it("watchSession keeps the record of a session that already has one", () => {
  watched({ m0: applied(1) })
  watchSession(SESSION)
  expect(ledgers()).toEqual({ m0: applied(1) })
})

describe("a step's section and item", () => {
  const A = net("a.nc")
  const at = (section?: string, item?: string) => add(A.id, { section, item })
  const fields = () => slice().viewState[refKey(A)]?.fields

  beforeEach(() => {
    seedStage(one([tab(A.id, { pinned: true })]))
    store().setFields(A, { section: "map" })
  })

  it("switches the section of a pinned open tab, asks for one focus and keeps the tabs", () => {
    send("m1", at("results", "f1"))
    expect(fields()).toEqual({ item: "f1" })
    expect(requestFocus).toHaveBeenCalledTimes(1)
    expect(slice().history.present.groups[0].tabs).toEqual([tab(A.id, { pinned: true })])
    expect(turnLedger(SESSION, "m1")?.sections).toEqual([
      { ref: A, before: { section: "map" }, after: { item: "f1" } },
    ])
    expect(marks()).toBe(1)
  })

  it("focuses once when the same cumulative part arrives twice", () => {
    send("m1", at("results", "f1"))
    send("m1", at("results", "f1"))
    expect(requestFocus).toHaveBeenCalledTimes(1)
  })

  it("leaves no undo mark for a step that changes neither layout nor section", () => {
    send("m1", at("map"))
    expect(marks()).toBe(0)
    expect(turnLedger(SESSION, "m1")).toMatchObject({ applied: 1, sections: [] })
  })

  it("keeps the first before and the last after of a tab over several steps", () => {
    send("m1", at("results", "f1"), at("tables"))
    expect(turnLedger(SESSION, "m1")?.sections).toEqual([
      { ref: A, before: { section: "map" }, after: { section: "tables" } },
    ])
  })

  it("waits for a project off screen to open", () => {
    useLayoutStore.setState({ activeProjectId: "other" })
    send("m1", at("results", "f1"))
    expect(fields()).toEqual({ section: "map" })
    store().setActiveProject(PROJECT)
    expect(fields()).toEqual({ item: "f1" })
    expect(requestFocus).toHaveBeenCalledTimes(1)
  })
})

describe("an item the assistant shows", () => {
  const width = window.innerWidth
  beforeEach(() => Object.assign(window, { innerWidth: 1440 }))
  afterEach(() => Object.assign(window, { innerWidth: width }))

  const item = (id: string): Add => ({
    surface: refOf(itemDesc(id, PROJECT)),
    slot: "side",
    anchor: null,
  })
  const layout = () => slice().history.present

  it("lands where a click would put it", () => {
    openItemTab(itemDesc("c1", PROJECT))
    const clicked = layout().groups.map((g) => [g.tabs.map((t) => t.ref), g.active, g.size])
    seedStage(one())
    send("m1", item("c1"))
    expect(layout().groups.map((g) => [g.tabs.map((t) => t.ref), g.active, g.size])).toEqual(
      clicked,
    )
    expect(tabs()).toEqual(["a", "c1"])
  })

  it("shares the new group with the items of later steps, and undo restores the single group", () => {
    send("m1", item("c1"))
    send("m1", item("c1"), item("t1"))
    expect(tabs()).toEqual(["a", "c1,t1"])
    const next = revertTurn(layout(), turnLedger(SESSION, "m1")!)
    expect(next).toEqual({ groups: one() })
  })
})
