/** The reply stream's layout parts, from frames to the layout store, through the real hook and store. */
import { act, waitFor } from "@testing-library/react"
import type { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest"
import "../kinds"
import { useSessionView } from "@/lib/api/queries/agent"
import type {
  AgentMessageResponse,
  AgentSessionView,
  LayoutNode,
  LayoutPart,
} from "@/lib/api/types"
import { renderAppHook, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { FLUSH_MS } from "@/lib/api/queries/agent"
import { createHistory } from "../layout/history"
import { refKey, type Layout } from "../layout/model"
import type { TabDescriptor } from "../kinds"
import { refOf, useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { TURNS_KEY, layoutCallbacks, resetController, watchSession } from "./controller"

const SESSION = "s1"
const PROJECT = "p1"
const VIEW_PATH = `/api/v1/agent/sessions/${SESSION}`

const tab = (id: string, flags: { pinned?: boolean; byAssistant?: boolean } = {}) => ({
  ref: { kind: "network", id },
  pinned: flags.pinned ?? false,
  byAssistant: flags.byAssistant ?? false,
})

/** The wire pane showing `shows`. */
const wirePane = (shows: string[]): LayoutNode => ({
  type: "pane",
  active: 0,
  tabs: shows.map((id) => ({ kind: "network", id })),
})
/** A part whose turn opened each tab of the pane in main. */
const part = (layout: LayoutNode, extra: Partial<LayoutPart> = {}): LayoutPart => ({
  type: "layout",
  layout,
  adds:
    layout.type === "pane"
      ? layout.tabs.map((surface) => ({
          surface,
          slot: "main" as const,
          anchor: null,
        }))
      : [],
  lines: ["Changed the stage"],
  ...extra,
})
const replace = (to: string) => part(wirePane([to]))

const row = (
  id: string,
  parts: LayoutPart[],
  status: AgentMessageResponse["status"] = "complete",
): AgentMessageResponse => ({
  id,
  role: "assistant",
  parts: { version: 1, parts },
  parts_seq: "0",
  active: true,
  status,
  created_at: "2026-01-01T00:00:00Z",
})

const view = (messages: AgentMessageResponse[], seq = "0"): AgentSessionView => ({
  id: SESSION,
  project_id: PROJECT,
  name: "Session",
  node_models: {},
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq,
  study: false,
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  monitors: [],
  messages,
})

function seedStage(layout: Layout, dirty: Record<string, true> = {}) {
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        history: createHistory(layout),
        focusedGroupId: "g1",
        viewState: {},
        dirty,
        recent: [],
      },
    },
  })
}
const oneGroup = (tabs = [tab("a")]): Layout => ({
  groups: [{ id: "g1", size: 100, active: 0, tabs }],
})

const slice = () => useLayoutStore.getState().projects[PROJECT]
const shown = () =>
  slice().history.present.groups.map((g) => g.tabs.map((t) => refKey(t.ref)).join(","))
const undoSteps = () => slice().history.past.length

let http: FetchStub
let client: QueryClient
const realSetTimeout = globalThis.setTimeout

function mount(initial: AgentSessionView) {
  http.route(VIEW_PATH, initial)
  return renderAppHook(
    () => ({
      query: useSessionView(SESSION, PROJECT, layoutCallbacks(PROJECT, SESSION)),
    }),
    { client, stub: http },
  )
}

/** Lets the open's snapshot sync. */
async function mounted(initial: AgentSessionView) {
  const hook = mount(initial)
  await waitFor(() => {
    expect(hook.result.current.query.isFetching).toBe(false)
    expect(hook.result.current.query.data).toBeDefined()
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })
  // The open's second fetch is the snapshot.
  await waitFor(() => expect(http.requests.filter((r) => r.path === VIEW_PATH)).toHaveLength(2))
  await flush()
  return hook
}

/** Waits out the frame batching with a real timer, which tests may have left unfaked. */
const flush = () =>
  act(async () => {
    await new Promise((r) => realSetTimeout(r, FLUSH_MS + 30))
  })

const source = () => ScriptedEventSource.instances.at(-1)!
const settle = async (
  messageId: string,
  parts: LayoutPart[],
  status: AgentMessageResponse["status"] = "complete",
) => {
  act(() => source().emit({ event: "message", message: row(messageId, parts, status) }))
  await flush()
}
const recorded = () => JSON.parse(localStorage.getItem(TURNS_KEY) ?? "{}")
/** A ledger of a turn that applied `applied` steps and nothing else. */
const applied = (n: number) => ({
  applied: n,
  opened: [],
  closed: [],
  activeBefore: [],
  shownAfter: [],
  sections: [],
})

beforeEach(() => {
  localStorage.clear()
  resetController()
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
  client = testQueryClient()
  seedStage(oneGroup())
  // A session this browser already watched, so the open seeds nothing.
  localStorage.setItem(TURNS_KEY, JSON.stringify({ [SESSION]: {} }))
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  resetController()
  client.clear()
  resetLayoutStore()
})

describe("a turn's layout part", () => {
  it("applies a settled message's layout once, as one undo step", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    const before = undoSteps()
    await settle("m1", [replace("b"), replace("c")])
    expect(shown()[0].split(",")).toContain("network:c")
    expect(shown()[0]).not.toContain("network:b")
    expect(undoSteps()).toBe(before + 1)
    expect(recorded()[SESSION].m1.applied).toBe(1)
  })

  it.each(["error", "cancelled", "interrupted"] as const)(
    "applies and keeps the steps of a turn that ended %s",
    async (status) => {
      await mounted(view([row("m1", [], "streaming")]))
      await settle("m1", [replace("b")], status)
      expect(shown()).toEqual(["network:a,network:b"])
      expect(recorded()[SESSION].m1.applied).toBe(1)
    },
  )

  it("does not apply a redelivered frame twice", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    act(() =>
      useLayoutStore.getState().revertAssistantTurn(PROJECT, "m1", oneGroup([tab("a")]), []),
    )
    await settle("m1", [replace("b")])
    expect(shown()).toEqual(["network:a"])
  })

  it("records the shown tab only of the groups the turn touched", async () => {
    seedStage({
      groups: [
        { id: "g1", size: 50, active: 0, tabs: [tab("a")] },
        { id: "g2", size: 50, active: 0, tabs: [tab("x")] },
      ],
    })
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    expect(recorded()[SESSION].m1.activeBefore).toEqual([{ kind: "network", id: "a" }])
  })

  it("records the tab a turn left shown when it only switched to an open tab", async () => {
    seedStage({ groups: [{ id: "g1", size: 100, active: 0, tabs: [tab("a"), tab("b")] }] })
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    expect(recorded()[SESSION].m1).toMatchObject({
      opened: [],
      activeBefore: [{ kind: "network", id: "a" }],
      shownAfter: [{ kind: "network", id: "b" }],
    })
  })

  it("applies nothing when a version switch republishes settled rows", async () => {
    localStorage.setItem(
      TURNS_KEY,
      JSON.stringify({ [SESSION]: { m1: applied(1), m2: applied(1) } }),
    )
    await mounted(
      view([row("m1", [replace("b")]), { ...row("m2", [replace("c")]), active: false }]),
    )
    const steps = undoSteps()
    act(() => {
      source().emit({
        event: "message",
        message: { ...row("m1", [replace("b")]), active: false },
      })
      source().emit({ event: "message", message: row("m2", [replace("c")]) })
    })
    await flush()
    expect(shown()).toEqual(["network:a"])
    expect(undoSteps()).toBe(steps)
  })

  it("applies nothing from a settled row that is not the active version", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [])
    act(() =>
      source().emit({
        event: "message",
        message: { ...row("m2", [replace("b")]), active: false },
      }),
    )
    await flush()
    expect(shown()).toEqual(["network:a"])
  })

  it("applies at once right after a group interaction", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    act(() => useLayoutStore.getState().activate({ kind: "network", id: "a" }))
    await settle("m1", [replace("b")])
    expect(shown()[0]).toContain("network:b")
  })

  it("keeps a dirty assistant tab the tab cap would close", async () => {
    const placed = ["a", "c", "d", "e", "f"].map((id) => tab(id, { byAssistant: true }))
    seedStage({ groups: [{ id: "g1", size: 100, active: 4, tabs: placed }] }, { "network:a": true })
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "network", id: "b" },
        slot: "main" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["a"]), { adds })])
    // The oldest assistant tab is dirty, so the cap closes the next one instead.
    expect(shown()).toEqual(["network:a,network:d,network:e,network:f,network:b"])
  })

  it("keeps an assistant compare whose half is dirty from the tab cap", async () => {
    const half: TabDescriptor = {
      kind: "network",
      path: "a",
      projectId: PROJECT,
    }
    const compare = refOf({
      kind: "compare",
      projectId: PROJECT,
      a: half,
      b: { kind: "network", path: "z", projectId: PROJECT },
    })
    const placed = [
      { ref: compare, pinned: false, byAssistant: true },
      ...["c", "d", "e", "f"].map((id) => tab(id, { byAssistant: true })),
    ]
    seedStage(
      { groups: [{ id: "g1", size: 100, active: 4, tabs: placed }] },
      { [refKey(refOf(half))]: true },
    )
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "network", id: "b" },
        slot: "main" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["b"]), { adds })])
    expect(slice().history.present.groups[0].tabs.map((t) => refKey(t.ref))).toContain(
      refKey(compare),
    )
  })

  it("marks the turn in the history instead of adding a state step", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    expect(slice().history.past.at(-1)).toEqual({
      kind: "turn",
      turn: { sessionId: SESSION, messageId: "m1" },
    })
  })

  it("keeps a pinned tab where it is and opens the replacement in the same group", async () => {
    seedStage(oneGroup([tab("a", { pinned: true })]))
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    expect(shown()).toEqual(["network:a,network:b"])
    expect(slice().history.present.groups[0].tabs[0].pinned).toBe(true)
  })

  it("closes the oldest assistant tab past the cap", async () => {
    const flagged = (id: string) => tab(id, { byAssistant: true })
    seedStage(oneGroup([tab("a"), flagged("e1"), flagged("e2"), flagged("e3"), flagged("e4")]))
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    expect(shown()).toEqual(["network:a,network:e2,network:e3,network:e4,network:b"])
  })

  it("writes the steps of two turns that queue behind one transition, in order", async () => {
    const pendingChanges: (() => void)[] = []
    Object.assign(document, {
      startViewTransition: (cb: () => void) => pendingChanges.push(cb),
    })
    try {
      await mounted(view([row("m1", [], "streaming")]))
      await settle("m1", [replace("b")])
      await settle("m2", [replace("c")])
      expect(pendingChanges).toHaveLength(1)
      act(() => pendingChanges.splice(0).forEach((run) => run()))
      expect(shown()).toEqual(["network:a,network:b,network:c"])
      expect(recorded()[SESSION].m1.applied).toBe(1)
      expect(recorded()[SESSION].m2.applied).toBe(1)
    } finally {
      delete (document as { startViewTransition?: unknown }).startViewTransition
    }
  })

  it("keeps a change made while the view transition was pending", async () => {
    const pendingChanges: (() => void)[] = []
    Object.assign(document, {
      startViewTransition: (cb: () => void) => pendingChanges.push(cb),
    })
    try {
      await mounted(view([row("m1", [], "streaming")]))
      await settle("m1", [replace("b")])
      expect(pendingChanges).toHaveLength(1)
      act(() => useLayoutStore.getState().open({ kind: "network", path: "u", projectId: PROJECT }))
      act(() => pendingChanges.forEach((run) => run()))
      expect(shown()[0]).toContain("network:u")
      expect(shown()[0]).toContain("network:b")
    } finally {
      delete (document as { startViewTransition?: unknown }).startViewTransition
    }
  })

  it("opens a recorded side add in main when there is one group", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "network", id: "b" },
        slot: "side" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["a"]), { adds })])
    expect(shown()).toEqual(["network:a,network:b"])
  })

  it("opens a recorded side add in the second group and leaves the focus", async () => {
    seedStage({
      groups: [
        { id: "g1", size: 60, active: 0, tabs: [tab("a")] },
        { id: "g2", size: 40, active: 0, tabs: [tab("c")] },
      ],
    })
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "network", id: "b" },
        slot: "side" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["a"]), { adds })])
    expect(shown()).toEqual(["network:a", "network:c,network:b"])
    expect(slice().focusedGroupId).toBe("g1")
  })

  it("activates a surface already on the stage in place", async () => {
    seedStage(oneGroup([tab("a"), tab("b")]))
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "network", id: "b" },
        slot: "main" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["a", "b"]), { adds })])
    expect(shown()).toEqual(["network:a,network:b"])
    expect(slice().history.present.groups[0].active).toBe(1)
  })
})

describe("reconnect bookkeeping", () => {
  it("applies only the newest unapplied part from a snapshot", async () => {
    localStorage.setItem(TURNS_KEY, JSON.stringify({ [SESSION]: { m0: applied(1) } }))
    await mounted(view([row("m0", [replace("b")]), row("m1", [replace("c")])]))
    expect(shown()[0]).toContain("network:c")
    expect(shown()[0]).not.toContain("network:b")
    expect(undoSteps()).toBe(1)
    expect(recorded()[SESSION].m1.applied).toBe(1)
  })

  it("does not let replayed frames of older messages undo the snapshot's newest layout", async () => {
    localStorage.setItem(TURNS_KEY, JSON.stringify({ [SESSION]: { m0: applied(1) } }))
    await mounted(view([row("m1", [replace("b")]), row("m2", [replace("c")])], "100-0"))
    expect(shown()[0]).toContain("network:c")
    expect(recorded()[SESSION].m2.applied).toBe(1)
    act(() => {
      source().emit({ event: "message", message: row("m1", [replace("b")]) }, "50-0")
      source().emit({ event: "message", message: row("m2", [replace("c")]) }, "60-0")
    })
    await flush()
    expect(shown()[0]).toContain("network:c")
    expect(shown()[0]).not.toContain("network:b")
    expect(recorded()[SESSION].m2.applied).toBe(1)
  })

  it("applies nothing for a session it never watched, and seeds the record", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [replace("b")])]))
    expect(shown()).toEqual(["network:a"])
    expect(recorded()[SESSION].m1.applied).toBe(1)
  })

  it("replays nothing of a failed turn's kept steps on reconnect", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    await settle("m2", [replace("c")], "error")
    expect(recorded()[SESSION].m2.applied).toBe(1)
    act(() => useLayoutStore.getState().open({ kind: "network", path: "u", projectId: PROJECT }))
    const before = shown()
    const steps = undoSteps()
    http.route(
      VIEW_PATH,
      view([row("m1", [replace("b")]), row("m2", [replace("c")], "error")], "100-0"),
    )
    act(() => {
      source().drop()
      source().open()
    })
    await flush()
    expect(http.requests.filter((r) => r.path === VIEW_PATH).length).toBeGreaterThan(2)
    expect(shown()).toEqual(before)
    expect(undoSteps()).toBe(steps)
    expect(recorded()[SESSION].m2.applied).toBe(1)
  })

  it("seeds every message as applied for a session first seen after a turn failed", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [replace("b")]), row("m2", [replace("c")], "error")]))
    expect(shown()).toEqual(["network:a"])
    expect(undoSteps()).toBe(0)
    expect(recorded()[SESSION].m1.applied).toBe(1)
    expect(recorded()[SESSION].m2.applied).toBe(1)
  })

  it("marks a session with no layout part as seen", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [])]))
    expect(recorded()[SESSION]).toEqual({})
  })
})

describe("dropped layouts", () => {
  let warn: MockInstance<typeof console.warn>
  const warnings = () => warn.mock.calls.map((c) => String(c[0]))
  beforeEach(() => {
    warn = vi.spyOn(console, "warn").mockImplementation(() => {})
  })
  afterEach(() => warn.mockRestore())

  it("applies a complete layout that arrives only in a snapshot for a watched session", async () => {
    localStorage.clear()
    watchSession(SESSION)
    await mounted(view([row("m1", [replace("b")])]))
    expect(shown()[0]).toContain("network:b")
    expect(warnings()).toEqual([])
  })

  it("keeps the record of a session that already has one", () => {
    localStorage.setItem(TURNS_KEY, JSON.stringify({ [SESSION]: { m0: applied(1) } }))
    watchSession(SESSION)
    expect(recorded()[SESSION]).toEqual({ m0: applied(1) })
  })

  it("applies nothing and stays silent for an unwatched snapshot with no layout", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [])]))
    expect(shown()).toEqual(["network:a"])
    expect(warnings()).toEqual([])
  })

  it("warns unwatched-session for an unwatched snapshot with a complete layout", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [replace("b")])]))
    expect(shown()).toEqual(["network:a"])
    expect(warnings()).toEqual(["Assistant layout m1 was not applied: unwatched-session"])
  })

  it("stays silent for an unwatched snapshot of an incomplete turn", async () => {
    localStorage.clear()
    await mounted(view([row("m1", [replace("b")], "error")]))
    expect(warnings()).toEqual([])
  })

  it("warns with the kind of an add it cannot map, once per layout", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    const adds = [
      {
        surface: { kind: "bogus", id: "x" },
        slot: "main" as const,
        anchor: null,
      },
      {
        surface: { kind: "bogus", id: "y" },
        slot: "main" as const,
        anchor: null,
      },
      {
        surface: { kind: "weird", id: "z" },
        slot: "main" as const,
        anchor: null,
      },
      {
        surface: { kind: "network", id: "b" },
        slot: "main" as const,
        anchor: null,
      },
    ]
    await settle("m1", [part(wirePane(["a", "b"]), { adds })])
    expect(shown()).toEqual(["network:a,network:b"])
    expect(warnings()).toEqual([
      "Assistant layout m1 was not applied: unmappable-surface:bogus,weird",
    ])
  })

  it("warns with the kind of a tab it cannot map", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    const layout: LayoutNode = {
      type: "pane",
      active: 0,
      tabs: [
        { kind: "network", id: "b" },
        { kind: "bogus", id: "x" },
      ],
    }
    await settle("m1", [part(layout)])
    expect(warnings()).toEqual(["Assistant layout m1 was not applied: unmappable-surface:bogus"])
  })

  it("stays silent for an applied layout, a handled key, an incomplete turn and a version switch", async () => {
    await mounted(view([row("m1", [], "streaming")]))
    await settle("m1", [replace("b")])
    await settle("m1", [replace("b")])
    await settle("m2", [replace("c")], "error")
    act(() => {
      source().emit({
        event: "message",
        message: { ...row("m1", [replace("b")]), active: false },
      })
      source().emit({ event: "message", message: row("m3", [replace("b")]) })
    })
    await flush()
    expect(warnings()).toEqual([])
  })
})
