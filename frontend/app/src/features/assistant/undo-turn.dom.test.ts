/** Which outcomes of a turn undo take the turn's mark off the layout history. */
import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { bindUser } from "@/lib/user-storage"
import { ME, recordInvalidations, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { markDirty, openTab, refOf, turnLedger, useLayoutStore } from "@/workspace"
import { listTabs, refKey } from "@/workspace/layout/model"
import { TURNS_KEY } from "@/workspace/assistant-layout/controller"
import { resetLayoutStore, stageKeys } from "@/workspace/layout/test-support"
import { undoTurn } from "./undo-turn"

const TURN = { sessionId: "s1", messageId: "m1" }
const TAB = { kind: "report", reportId: "r1", projectId: "p1" } as const
const LATER = { kind: "report", reportId: "r2", projectId: "p1" } as const
const UNDO = "/api/v1/agent/sessions/s1/messages/m1/undo"
const UNDONE = {
  undone: {
    stopped_runs: [],
    kept_runs: [],
    kept_documents: [],
    deleted_documents: [],
    kept_files: [],
    study_steps: [],
    restored_files: 0,
  },
}

let http: FetchStub

const hasMark = () =>
  useLayoutStore.getState().projects.p1.history.past.some((e) => e.kind === "turn")

beforeEach(() => {
  http = stubFetch()
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("p1")
  useDialogStore.setState({ open: null })
  localStorage.clear()
  bindUser(ME.id)
})

/** A ledger whose turn opened `TAB`. */
function turnOpenedTab() {
  localStorage.setItem(
    `${TURNS_KEY}:${ME.id}`,
    JSON.stringify({
      s1: {
        m1: {
          applied: 1,
          opened: [{ ref: refOf(TAB), group: 0, mates: [], others: [] }],
          closed: [],
          activeBefore: [],
          shownAfter: [],
          sections: [],
        },
      },
    }),
  )
}

const NET = { kind: "network", path: "a.nc", projectId: "p1" } as const
const sectionOf = () => useLayoutStore.getState().projects.p1.viewState[refKey(refOf(NET))]?.fields

/** A turn that switched the network tab from the map to its default section. */
function turnSwitchedSection() {
  openTab(NET)
  useLayoutStore.getState().setFields(refOf(NET), { section: "map" })
  useLayoutStore.getState().setFields(refOf(NET), { section: "results" })
  useLayoutStore.getState().markTurn("p1", TURN)
  localStorage.setItem(
    `${TURNS_KEY}:${ME.id}`,
    JSON.stringify({
      s1: {
        m1: {
          applied: 1,
          opened: [],
          closed: [],
          activeBefore: [],
          shownAfter: [],
          sections: [{ ref: refOf(NET), before: { section: "map" }, after: {} }],
        },
      },
    }),
  )
}

describe("undoTurn sections", () => {
  it("restores the section the turn switched", async () => {
    http.route(UNDO, UNDONE)
    turnSwitchedSection()
    await undoTurn(new QueryClient(), TURN)
    expect(sectionOf()).toEqual({ section: "map" })
    expect(turnLedger("s1", "m1")?.kept).toEqual([])
    expect(hasMark()).toBe(false)
  })

  it("leaves a section the user picked since", async () => {
    http.route(UNDO, UNDONE)
    turnSwitchedSection()
    useLayoutStore.getState().setFields(refOf(NET), { section: "tables" })
    await undoTurn(new QueryClient(), TURN)
    expect(sectionOf()).toEqual({ section: "tables" })
    expect(turnLedger("s1", "m1")?.kept).toEqual([refOf(NET)])
  })

  it("undo restores the section and redo switches it again after a final refusal", async () => {
    http.route(UNDO, { detail: "This turn was already undone" }, 409)
    turnSwitchedSection()
    await undoTurn(new QueryClient(), TURN)
    expect(hasMark()).toBe(false)
    expect(sectionOf()).toEqual({})
    useLayoutStore.getState().undo()
    expect(sectionOf()).toEqual({ section: "map" })
    useLayoutStore.getState().redo()
    expect(sectionOf()).toEqual({})
  })
})

describe("undoTurn", () => {
  it("posts one undo while one for the same turn is in flight", async () => {
    http.route(UNDO, UNDONE)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    turnOpenedTab()

    const client = new QueryClient()
    const invalidated = recordInvalidations(client)

    // The card's button and the undo shortcut both reach this.
    await Promise.all([undoTurn(client, TURN), undoTurn(client, TURN)])

    expect(http.requests.filter((r) => r.path === UNDO)).toHaveLength(1)
    // An undone turn may have edited a document that is open.
    expect(invalidated).toContainEqual(["document"])
    expect(toasts()).toEqual([])
  })

  it("records a tab the user pinned as kept", async () => {
    http.route(UNDO, UNDONE)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    useLayoutStore.getState().pin(refOf(TAB), true)
    turnOpenedTab()

    await undoTurn(new QueryClient(), TURN)

    expect(stageKeys()).toEqual([refKey(refOf(TAB))])
    expect(turnLedger("s1", "m1")?.kept).toEqual([refOf(TAB)])
  })

  it("records a dirty tab as kept until the discard dialog closes it", async () => {
    http.route(UNDO, UNDONE)
    useLayoutStore.getState().markTurn("p1", TURN)
    openTab(TAB)
    markDirty(TAB)
    turnOpenedTab()

    await undoTurn(new QueryClient(), TURN)
    expect(turnLedger("s1", "m1")?.kept).toEqual([refOf(TAB)])

    const dialog = useDialogStore.getState().open
    if (dialog?.kind === "discard-tab") dialog.discard()
    expect(turnLedger("s1", "m1")?.kept).toEqual([])
  })

  it("reverts its own project after a switch and leaves the other one's dirty tabs alone", async () => {
    const other = { kind: "report", reportId: "r9", projectId: "p2" } as const
    openTab(LATER)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    turnOpenedTab()
    let switchedTo: unknown
    http.route(
      UNDO,
      () => {
        useLayoutStore.getState().setActiveProject("p2")
        openTab(other)
        markDirty(other)
        switchedTo = useLayoutStore.getState().projects.p2
        return UNDONE
      },
      200,
    )

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(false)
    expect(stageKeys("p1")).toEqual([refKey(refOf(LATER))])
    expect(useDialogStore.getState().open).toBeNull()
    expect(useLayoutStore.getState().projects.p2).toBe(switchedTo)
    expect(useLayoutStore.getState().projects.p2.dirty).toEqual({ "report:r9": true })
  })

  it("strips the turn's tabs from the later undo steps", async () => {
    http.route(UNDO, UNDONE)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    // The user opens another tab after the turn, so an undo step holds the turn's tab.
    openTab(LATER)
    turnOpenedTab()

    await undoTurn(new QueryClient(), TURN)
    expect(stageKeys()).toEqual([refKey(refOf(LATER))])
    useLayoutStore.getState().undo()

    expect(stageKeys()).not.toContain(refKey(refOf(TAB)))
  })

  it("strips the turn's tabs from the later undo steps while the discard dialog waits", async () => {
    http.route(UNDO, UNDONE)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    openTab(LATER)
    markDirty(TAB)
    turnOpenedTab()

    await undoTurn(new QueryClient(), TURN)
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab" })
    const past = useLayoutStore.getState().projects.p1.history.past
    const top = past.at(-1)

    expect(top?.kind === "state" && listTabs(top.value).map((t) => refKey(t.ref))).toEqual([])
  })

  it("drops the turn's mark when the discard dialog is left unanswered", async () => {
    http.route(UNDO, UNDONE)
    useLayoutStore.getState().markTurn("p1", TURN)
    openTab(TAB)
    markDirty(TAB)
    // The turn opened the dirty tab, so the revert would close it and ask first.
    turnOpenedTab()
    await undoTurn(new QueryClient(), TURN)

    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab" })
    expect(hasMark()).toBe(false)
  })

  it("keeps the turn's mark for a retry while a run holds the files", async () => {
    http.route(UNDO, { detail: "not yet", code: "run_in_progress" }, 409)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(true)
    expect(toasts()).toMatchObject([
      { kind: "error", message: expect.stringMatching(/run is still holding/i) },
    ])
  })

  it("keeps the turn's mark and names the file the history refuses", async () => {
    const detail = "'big.nc' is larger than the 100 MB the project's history takes."
    http.route(UNDO, { detail, code: "project_file_refused" }, 422)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(true)
    expect(toasts()).toMatchObject([{ kind: "error", message: detail }])
  })

  it("keeps the turn's mark while the turn is still running", async () => {
    http.route(UNDO, { detail: "The turn is still running", code: "turn_running" }, 409)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(true)
    expect(toasts()).toMatchObject([
      { kind: "error", message: expect.stringMatching(/still running/i) },
    ])
  })

  it("drops the turn's mark when the server refuses for good", async () => {
    http.route(UNDO, { detail: "This turn was already undone" }, 409)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(false)
    expect(toasts()).toMatchObject([{ kind: "error" }])
  })

  it("leaves the turn's tabs undoable as a layout step when the server refuses for good", async () => {
    http.route(UNDO, { detail: "This turn was already undone" }, 409)
    openTab(TAB)
    useLayoutStore.getState().markTurn("p1", TURN)
    openTab(LATER)
    turnOpenedTab()

    await undoTurn(new QueryClient(), TURN)
    expect(hasMark()).toBe(false)
    useLayoutStore.getState().undo()
    expect(stageKeys()).toEqual([refKey(refOf(TAB))])
    useLayoutStore.getState().undo()
    expect(stageKeys()).toEqual([])
    useLayoutStore.getState().redo()
    expect(stageKeys()).toEqual([refKey(refOf(TAB))])
  })

  it("drops the turn's mark when its session is gone", async () => {
    http.route(UNDO, { detail: "Session not found" }, 404)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(false)
    expect(toasts()).toMatchObject([{ kind: "error" }])
  })

  it("keeps the turn's mark when the request fails without an answer", async () => {
    http.route(UNDO, { detail: "Internal Server Error" }, 500)
    useLayoutStore.getState().markTurn("p1", TURN)

    await undoTurn(new QueryClient(), TURN)

    expect(hasMark()).toBe(true)
  })
})
