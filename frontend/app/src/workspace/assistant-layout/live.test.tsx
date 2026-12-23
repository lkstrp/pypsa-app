/** A turn's layout steps from the live stream to the stage, through the real hook and stores. */
import { act, waitFor } from "@testing-library/react"
import type { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import "../kinds"
import { FLUSH_MS, useSessionView } from "@/lib/api/queries/agent"
import type {
  AgentMessageResponse,
  AgentSessionView,
  ChangeCardPart,
  LayoutPart,
  MessagePart,
  WireFrame,
} from "@/lib/api/types"
import { renderAppHook, stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { createHistory } from "../layout/history"
import { refKey, type Layout } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import { layoutCallbacks, resetController, turnLedger } from "./controller"

const SESSION = "s1"
const PROJECT = "p1"
const VIEW_PATH = `/api/v1/agent/sessions/${SESSION}`

const tab = (id: string) => ({
  ref: { kind: "network", id },
  pinned: false,
  byAssistant: false,
})
/** The cumulative part after steps that opened each of `ids` in main, in order. */
const upTo = (...ids: string[]): LayoutPart => ({
  type: "layout",
  layout: { type: "pane", active: 0, tabs: ids.map((id) => ({ kind: "network", id })) },
  adds: ids.map((id) => ({ surface: { kind: "network", id }, slot: "main", anchor: null })),
  lines: ["Changed the stage"],
})
const card: ChangeCardPart = {
  type: "change-card",
  live: true,
  restorable: false,
  undoable: false,
  files: [],
  opened: [],
  switched: 0,
  documents: [],
  runs: [],
  study_steps: [],
}

const row = (
  id: string,
  parts: MessagePart[],
  status: AgentMessageResponse["status"] = "streaming",
  active = true,
): AgentMessageResponse => ({
  id,
  role: "assistant",
  parts: { version: 1, parts },
  parts_seq: "0",
  active,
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

function seedStage(layout: Layout, focusedGroupId = "g1") {
  resetLayoutStore()
  useLayoutStore.setState({
    activeProjectId: PROJECT,
    projects: {
      [PROJECT]: {
        history: createHistory(layout),
        focusedGroupId,
        viewState: {},
        dirty: {},
        recent: [],
      },
    },
  })
}
const oneGroup = (): Layout => ({ groups: [{ id: "g1", size: 100, active: 0, tabs: [tab("a")] }] })

const slice = () => useLayoutStore.getState().projects[PROJECT]
const shown = () =>
  slice().history.present.groups.map((g) => g.tabs.map((t) => refKey(t.ref)).join(","))

let http: FetchStub
let client: QueryClient
const realSetTimeout = globalThis.setTimeout

async function mounted(initial: AgentSessionView) {
  http.route(VIEW_PATH, initial)
  const before = http.requests.filter((r) => r.path === VIEW_PATH).length
  const hook = renderAppHook(
    () => useSessionView(SESSION, PROJECT, layoutCallbacks(PROJECT, SESSION)),
    { client, stub: http },
  )
  await waitFor(() => expect(ScriptedEventSource.instances).toHaveLength(1))
  await waitFor(() =>
    expect(http.requests.filter((r) => r.path === VIEW_PATH)).toHaveLength(before + 2),
  )
  await flush()
  return hook
}
const flush = () =>
  act(async () => {
    await new Promise((r) => realSetTimeout(r, FLUSH_MS + 30))
  })
const source = () => ScriptedEventSource.instances.at(-1)!
const send = async (frame: WireFrame) => {
  act(() => source().emit(frame))
  await flush()
}
const partFrame = (messageId: string, index: number, part: MessagePart): WireFrame => ({
  event: "part",
  message_id: messageId,
  index,
  part,
})

beforeEach(() => {
  localStorage.clear()
  resetController()
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
  client = testQueryClient()
  seedStage(oneGroup())
  // A session this browser already watches.
  localStorage.setItem("pypsa-assistant-turns", JSON.stringify({ [SESSION]: {} }))
})
afterEach(() => {
  vi.unstubAllGlobals()
  resetController()
  client.clear()
  resetLayoutStore()
})

describe("a turn's live layout steps", () => {
  it("shows a tab before the message completes", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    expect(shown()).toEqual(["network:a,network:b"])
  })

  it("applies each of two steps in order as it arrives", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    expect(shown()).toEqual(["network:a,network:b"])
    await send(partFrame("m1", 1, upTo("b", "c")))
    expect(shown()).toEqual(["network:a,network:b,network:c"])
  })

  it("applies a repeated cumulative part once", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    act(() => useLayoutStore.getState().close({ kind: "network", id: "b" }))
    await send(partFrame("m1", 0, upTo("b")))
    expect(shown()).toEqual(["network:a"])
  })

  it("adds no duplicates when the page reloads mid-turn", async () => {
    const hook = await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    act(() => useLayoutStore.getState().close({ kind: "network", id: "b" }))
    hook.unmount()
    client.clear()
    // A reload keeps storage and the stage and loses the controller's memory.
    resetController()
    ScriptedEventSource.reset()
    await mounted(view([row("m1", [upTo("b", "c")])]))
    expect(shown()).toEqual(["network:a,network:c"])
  })

  it("keeps the steps of an interrupted turn", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    await send({
      event: "message",
      message: row("m1", [upTo("b", "c")], "interrupted"),
    })
    expect(shown()).toEqual(["network:a,network:b,network:c"])
  })

  it("applies nothing when a version switch makes a settled attempt active", async () => {
    await mounted(view([row("m1", [], "complete")]))
    await send({
      event: "message",
      message: { ...row("m2", [upTo("b")], "complete"), version_count: 2, version_index: 1 },
    })
    expect(shown()).toEqual(["network:a"])
    expect(turnLedger(SESSION, "m2")).toBeNull()
  })

  it("leaves the focused group and a focused composer where they are", async () => {
    seedStage(
      {
        groups: [
          { id: "g1", size: 60, active: 0, tabs: [tab("a")] },
          { id: "g2", size: 40, active: 0, tabs: [tab("z")] },
        ],
      },
      "g2",
    )
    const composer = document.body.appendChild(document.createElement("textarea"))
    composer.focus()
    try {
      await mounted(view([row("m1", [])]))
      await send(partFrame("m1", 0, upTo("b")))
      expect(shown()).toEqual(["network:a,network:b", "network:z"])
      expect(slice().focusedGroupId).toBe("g2")
      expect(document.activeElement).toBe(composer)
    } finally {
      composer.remove()
    }
  })

  it("keeps a user move made between two steps", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    act(() => {
      useLayoutStore.getState().open({ kind: "network", path: "u", projectId: PROJECT })
      useLayoutStore.getState().close({ kind: "network", id: "a" })
    })
    await send(partFrame("m1", 1, upTo("b", "c")))
    expect(shown()).toEqual(["network:b,network:u,network:c"])
  })

  it("adds a turn entry for a turn that only has a change card", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, card))
    expect(slice().history.past.at(-1)).toEqual({
      kind: "turn",
      turn: { sessionId: SESSION, messageId: "m1" },
    })
  })

  it("records the tabs a turn opened, in their group, and the tab shown before it", async () => {
    await mounted(view([row("m1", [])]))
    await send(partFrame("m1", 0, upTo("b")))
    await send(partFrame("m1", 1, upTo("b", "c")))
    expect(turnLedger(SESSION, "m1")).toEqual({
      applied: 2,
      opened: [
        {
          ref: { kind: "network", id: "b" },
          group: 0,
          mates: [{ kind: "network", id: "a" }],
          others: [],
        },
        {
          ref: { kind: "network", id: "c" },
          group: 0,
          mates: [
            { kind: "network", id: "a" },
            { kind: "network", id: "b" },
          ],
          others: [],
        },
      ],
      closed: [],
      activeBefore: [{ kind: "network", id: "a" }],
      shownAfter: [{ kind: "network", id: "c" }],
      sections: [],
    })
  })
})
