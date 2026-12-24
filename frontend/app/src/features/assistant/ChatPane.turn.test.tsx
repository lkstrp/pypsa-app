/** ChatPane tests: ChatPane.turn.test.tsx. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import {
  PROJECT,
  recordInvalidations,
  stubClipboard,
  toasts,
  type RecordedRequest,
} from "@/test/query-harness"
import type { ChangeCardPart } from "@/lib/api/types"
import { useDialogStore } from "@/lib/stores/dialogs"
import { refOf, useLayoutStore, type TabDescriptor } from "@/workspace"
import { TURNS_KEY } from "@/workspace/assistant-layout/controller"
import { ScriptedEventSource, settledFrame } from "@/test/scripted-event-source"
import {
  MESSAGES_PATH,
  type TestMessage,
  assistantMessage,
  eventMessage,
  http,
  isSend,
  setRestoreClipboard,
  settled,
  setup,
  source,
  streamingMessage,
  toolCall,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane turn header", () => {
  it("leaves a finished assistant turn and the user turn without a logo", async () => {
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Two networks." }],
          },
        }),
      ],
    })

    expect(await screen.findByText("Two networks.")).toBeTruthy()

    const turns = Array.from(document.querySelectorAll('[data-slot="ai-message"]'))
    expect(turns.some((t) => t.textContent?.includes("Assistant"))).toBe(false)
    const user = turns.find((t) => t.getAttribute("data-from") === "user")!
    const assistant = turns.find((t) => t.getAttribute("data-from") === "assistant")!
    expect(assistant.querySelector('[data-slot="logo-bars"]')).toBeNull()
    expect(user.querySelector('[data-slot="logo-bars"]')).toBeNull()
  })
})

describe("ChatPane live turn", () => {
  it("pulses the logo until the turn has something to show, then drops it", async () => {
    setup({ messages: [streamingMessage] })
    await settled()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    act(() =>
      source().emit({
        event: "text-delta",
        message_id: "m2",
        delta: "Two networks.",
      }),
    )
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()
    expect(document.querySelector('[data-slot="thinking-logo"]')).toBeNull()
  })
})

describe("ChatPane persisted turn states", () => {
  it("keeps the stopped treatment on a cancelled message after a reload", async () => {
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Half an answer" }],
          },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
  })

  const REGENERATE_PATH = (id: string) => `${MESSAGES_PATH}/${id}/regenerate`
  const isRegenerate = (id: string) => (r: RecordedRequest) =>
    r.method === "POST" && r.path === REGENERATE_PATH(id)

  it("retries a failed last reply through regenerate, never re-posting the user text", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Compare my networks"),
        assistantMessage({
          status: "error",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "I started to" }],
          },
        }),
      ],
    })

    expect(await screen.findByText(/something went wrong/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("gives no Retry to a failed reply that is not the last", async () => {
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        assistantMessage({ id: "a1", status: "error" }),
        userMessage("Second question", { id: "u2" }),
        assistantMessage({
          id: "a2",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Second answer" }],
          },
        }),
      ],
    })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getByText(/something went wrong/i)).toBeTruthy()
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
  })

  it("retries an interrupted last reply through regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Optimise the grid"),
        assistantMessage({
          status: "interrupted",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Working on it" }],
          },
        }),
      ],
    })

    expect(await screen.findByText(/interrupted by a server restart/i)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))

    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
    expect(http.requests.some(isSend)).toBe(false)
  })

  it("retries an interrupted resume turn too", async () => {
    http.route(REGENERATE_PATH("a2"), { message_id: "a3" }, 200)
    setup({
      messages: [eventMessage(), assistantMessage({ id: "a2", status: "interrupted" })],
    })

    await userEvent.click(await screen.findByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("a2"))).toBe(true))
  })

  it("shows Retry on a cancelled last reply, wired to regenerate", async () => {
    http.route(REGENERATE_PATH("m2"), { message_id: "m3" }, 200)
    setup({
      messages: [
        userMessage("Go"),
        assistantMessage({
          status: "cancelled",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Half an answer" }],
          },
        }),
      ],
    })

    expect(await screen.findByText("Stopped")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /retry/i }))
    await waitFor(() => expect(http.requests.some(isRegenerate("m2"))).toBe(true))
  })

  it("settles a streaming reply as stopped when its cancelled frame lands", async () => {
    ScriptedEventSource.script = [{ event: "text-delta", message_id: "m2", delta: "Partial" }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    expect(await screen.findByText("Partial")).toBeTruthy()
    act(() =>
      source().emit(
        settledFrame("m2", "cancelled", {
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Partial, saved" }],
          },
        }),
      ),
    )

    expect(await screen.findByText("Partial, saved")).toBeTruthy()
    expect(screen.getByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
    expect(ScriptedEventSource.instances).toHaveLength(1)
  })

  it("shows the failure's own text on a reply its error frame settles", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })

    act(() => {
      source().emit(
        settledFrame("m2", "error", {
          failure: { kind: "timeout", message: "Turn timed out" },
        }),
      )
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("Turn timed out")).toBeTruthy()
    expect(screen.queryByText(/something went wrong/i)).toBeNull()
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()
  })

  it("keeps Retry and the provider's text for a provider 5xx", async () => {
    setup({ messages: [userMessage("hi"), streamingMessage] })
    await screen.findByRole("button", { name: "Stop" })
    act(() => {
      source().emit(
        settledFrame("m2", "error", {
          failure: {
            kind: "provider",
            message: "The model provider is unavailable.",
            status: 503,
          },
        }),
      )
    })

    expect(await screen.findByRole("button", { name: /retry/i })).toBeTruthy()
    expect(screen.getByText("The model provider is unavailable.")).toBeTruthy()
    expect(screen.queryByText(/model settings/i)).toBeNull()
  })

  describe("a provider refusal of the model settings", () => {
    const REFUSAL = "status_code: 404, model_name: gpt-x, body: {'error': 'no such model'}"
    const refusal = {
      kind: "provider" as const,
      message: REFUSAL,
      status: 404,
    }

    const failTurn = async (modelManagement?: "admin_page") => {
      setup({
        messages: [userMessage("hi"), streamingMessage],
        modelManagement,
      })
      await screen.findByRole("button", { name: "Stop" })
      act(() => source().emit(settledFrame("m2", "error", { failure: refusal })))
      await screen.findByText(REFUSAL)
    }

    it("shows the provider's message with no Retry and links an admin to the model settings", async () => {
      await failTurn("admin_page")

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      const link = await screen.findByRole("link", {
        name: "Check model settings",
      })
      expect(link).toHaveAttribute("href", "/admin/models")
      expect(link.className).toContain("border")
      expect(link.className).not.toContain("underline")
    })

    it("tells anyone else to ask an admin, with no link", async () => {
      await failTurn()

      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Check model settings" })).toBeNull()
    })

    it("renders the refusal from a reloaded view the same way", async () => {
      setup({
        messages: [userMessage("hi"), assistantMessage({ status: "error", failure: refusal })],
      })

      expect(await screen.findByText(REFUSAL)).toBeTruthy()
      expect(screen.queryByRole("button", { name: /retry/i })).toBeNull()
      expect(screen.getByText("Ask an admin to check the assistant's model settings")).toBeTruthy()
    })
  })
})

describe("ChatPane turn controls", () => {
  const answered = assistantMessage({
    created_at: "2026-08-17T12:00:00Z",
    parts: { version: 1, parts: [{ type: "text", text: "Two networks." }] },
  })

  it("footnotes the tokens a turn cost in a tooltip", async () => {
    setup({
      messages: [{ ...answered, input_tokens: 1200, output_tokens: 340 }],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("adds the cached count to the token tooltip when tokens were reused", async () => {
    setup({
      messages: [
        {
          ...answered,
          input_tokens: 1200,
          output_tokens: 340,
          cache_read_tokens: 900,
        },
      ],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out / 900 cached)")).toBeTruthy()
  })

  it("leaves the cached count out of the tooltip when nothing was cached", async () => {
    setup({
      messages: [
        {
          ...answered,
          input_tokens: 1200,
          output_tokens: 340,
          cache_read_tokens: 0,
        },
      ],
    })
    await userEvent.hover(await screen.findByLabelText("Token usage"))
    expect(await screen.findByText("1k tokens (1k in / 340 out)")).toBeTruthy()
  })

  it("leaves out the token trigger when the turn has no usage recorded", async () => {
    setup({
      messages: [{ ...answered, input_tokens: null, output_tokens: null }],
    })
    expect(await screen.findByText("Two networks.")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Token usage" })).toBeNull()
  })

  it("shows when the turn landed and copies its text", async () => {
    const { writeText, restore } = stubClipboard()
    setRestoreClipboard(restore)
    setup({ messages: [answered] })

    expect(await screen.findByText(/17 Aug/)).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Two networks.")
  })

  it("offers no copy control on a stopped turn that only ran tools", async () => {
    const call = toolCall("t1", "write_report")
    ScriptedEventSource.script = [{ event: "part", message_id: "m2", index: 0, part: call }]
    setup({ messages: [streamingMessage] })

    await screen.findByRole("button", { name: "Stop" })
    await screen.findByText("write_report")
    act(() =>
      source().emit(
        settledFrame("m2", "cancelled", {
          parts: { version: 1, parts: [call] },
        }),
      ),
    )

    expect(await screen.findByText("Stopped")).toBeTruthy()
    expect(screen.queryByRole("button", { name: /copy/i })).toBeNull()
    expect(screen.getByText(/17 Aug/)).toBeTruthy()
  })

  it("copies what a stopped turn managed to write", async () => {
    const { writeText, restore } = stubClipboard()
    setRestoreClipboard(restore)
    setup({
      messages: [
        assistantMessage({
          status: "cancelled",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "Half an answer" }],
          },
        }),
      ],
    })

    expect(await screen.findByText("Half an answer")).toBeTruthy()
    await userEvent.click(screen.getByRole("button", { name: /copy/i }))
    expect(writeText).toHaveBeenCalledWith("Half an answer")
  })
})

describe("ChatPane covered run chips", () => {
  const listing: ChangeCardPart = {
    type: "change-card",
    files: [],
    restorable: true,
    undoable: false,
    tabs: [],
    runs: [{ run_id: "run-1", name: "row of run-1" }],
    documents: [],
    study_steps: [],
    live: false,
  }
  const chip = (id: string) => ({ type: "run-ref" as const, run_id: id, name: `chip of ${id}` })
  const event = (id: string, parts: NonNullable<TestMessage["parts"]["parts"]>) =>
    eventMessage({ id, parts: { version: 1, parts } })

  it("drops the chip of a run an earlier turn card lists, and the row left empty", async () => {
    http.route("/api/v1/projects/p1", PROJECT, 200)
    for (const id of ["run-1", "run-2"])
      http.route(`/api/v1/runs/${id}`, { detail: "Run not found" }, 404)
    setup({
      messages: [
        event("e0", [chip("run-1")]),
        assistantMessage({ id: "a1", parts: { version: 1, parts: [listing] } }),
        event("e1", [{ type: "text", text: "Run finished" }, chip("run-1")]),
        event("e2", [chip("run-1"), chip("run-2")]),
      ],
    })

    expect(await screen.findByText("row of run-1")).toBeInTheDocument()
    // The one above the card stays.
    expect(screen.getAllByText("chip of run-1")).toHaveLength(1)
    expect(screen.getByText("chip of run-2")).toBeInTheDocument()
    expect(screen.queryByText("Run finished")).not.toBeInTheDocument()
    expect(screen.getAllByTestId("event-row")).toHaveLength(2)
  })
})

describe("ChatPane turn card undo", () => {
  const marked = () =>
    useLayoutStore.getState().projects.p1.history.past.some((e) => e.kind === "turn")
  const UNDO_PATH = (id: string) => `${MESSAGES_PATH}/${id}/undo`
  const isUndo = (id: string) => (r: RecordedRequest) =>
    r.method === "POST" && r.path === UNDO_PATH(id)
  const card = (over: Partial<ChangeCardPart> = {}): ChangeCardPart => ({
    type: "change-card",
    files: [{ path: "config.yaml", status: "modified", additions: 1, deletions: 0 }],
    from_tree: "aaa",
    to_tree: "bbb",
    restorable: true,
    undoable: true,
    tabs: [],
    runs: [],
    documents: [],
    study_steps: [],
    live: false,
    ...over,
  })
  beforeEach(() => http.route("/api/v1/projects/p1", PROJECT, 200))
  const turn = (id: string, over: Partial<ChangeCardPart> = {}) =>
    assistantMessage({ id, parts: { version: 1, parts: [card(over)] } })

  it("offers Undo turn on the last reply only", async () => {
    setup({
      messages: [
        userMessage("one", { id: "u1" }),
        turn("a1"),
        userMessage("two", { id: "u2" }),
        turn("a2"),
      ],
    })

    expect(await screen.findAllByTestId("turn-card")).toHaveLength(2)
    expect(screen.getAllByRole("button", { name: "Undo turn" })).toHaveLength(1)
    const last = screen.getAllByTestId("turn-card")[1]
    expect(last.querySelector("button")).not.toBeNull()
  })

  const undone = {
    undone: {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: [],
      deleted_documents: [],
      kept_files: [],
      study_steps: [],
      restored_files: 1,
    },
  }

  /** A ledger whose turn a1 opened `tab` in group 0 beside `mate`. */
  function turnOpenedBeside(tab: TabDescriptor, mate: TabDescriptor) {
    localStorage.setItem(
      TURNS_KEY,
      JSON.stringify({
        s1: {
          a1: {
            applied: 1,
            opened: [{ ref: refOf(tab), group: 0, mates: [refOf(mate)], others: [] }],
            closed: [],
            activeBefore: [],
            shownAfter: [],
            sections: [],
          },
        },
      }),
    )
  }

  it("posts the undo and reverts the turn's tabs", async () => {
    const A = { kind: "network", path: "a", projectId: "p1" } as const
    const B = { kind: "network", path: "b", projectId: "p1" } as const
    useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
    useLayoutStore.getState().open(A)
    useLayoutStore.getState().open(B)
    turnOpenedBeside(B, A)
    useLayoutStore.getState().markTurn("p1", { sessionId: "s1", messageId: "a1" })
    http.route(UNDO_PATH("a1"), undone, 200)
    setup({ messages: [userMessage("go", { id: "u1" }), turn("a1")] })

    await userEvent.click(await screen.findByRole("button", { name: "Undo turn" }))

    await waitFor(() => expect(http.requests.some(isUndo("a1"))).toBe(true))
    const slice = () => useLayoutStore.getState().projects.p1
    await waitFor(() => expect(marked()).toBe(false))
    const tabs = slice().history.present.groups.flatMap((g) => g.tabs.map((t) => t.ref))
    expect(tabs).toEqual([refOf(A)])
  })

  it("drops the mark and toasts when the server answers 409", async () => {
    useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
    useLayoutStore.getState().open({ kind: "network", path: "a", projectId: "p1" })
    useLayoutStore.getState().markTurn("p1", { sessionId: "s1", messageId: "a1" })
    http.route(UNDO_PATH("a1"), { detail: "not the last reply" }, 409)
    setup({ messages: [userMessage("go", { id: "u1" }), turn("a1")] })

    await userEvent.click(await screen.findByRole("button", { name: "Undo turn" }))

    await waitFor(() => expect(toasts().length).toBeGreaterThan(0))
    expect(marked()).toBe(false)
  })

  it("invalidates open report details when the undo succeeds", async () => {
    useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
    http.route(UNDO_PATH("a1"), undone, 200)
    const { client } = setup({
      messages: [userMessage("go", { id: "u1" }), turn("a1")],
    })
    const keys = recordInvalidations(client)

    await userEvent.click(await screen.findByRole("button", { name: "Undo turn" }))

    await waitFor(() => expect(keys).toContainEqual(["document"]))
  })

  it.each(["cancelled", "error", "interrupted"] as const)(
    "offers Undo turn on a %s last reply",
    async (status) => {
      setup({
        messages: [
          userMessage("go", { id: "u1" }),
          assistantMessage({
            id: "a1",
            status,
            parts: { version: 1, parts: [card()] },
          }),
        ],
      })

      expect(await screen.findByRole("button", { name: "Undo turn" })).toBeTruthy()
    },
  )

  it("reverts the layout of the project the turn belongs to after a project switch", async () => {
    const A = { kind: "network", path: "a", projectId: "p1" } as const
    const B = { kind: "network", path: "b", projectId: "p1" } as const
    useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
    useLayoutStore.getState().open(A)
    useLayoutStore.getState().open(B)
    turnOpenedBeside(B, A)
    useLayoutStore.getState().markTurn("p1", { sessionId: "s1", messageId: "a1" })
    http.route(
      UNDO_PATH("a1"),
      () => {
        useLayoutStore.setState({ activeProjectId: "p2" })
        return undone
      },
      200,
    )
    setup({ messages: [userMessage("go", { id: "u1" }), turn("a1")] })

    await userEvent.click(await screen.findByRole("button", { name: "Undo turn" }))

    await waitFor(() => expect(marked()).toBe(false))
    const tabs = useLayoutStore
      .getState()
      .projects.p1.history.present.groups.flatMap((g) => g.tabs.map((t) => t.ref))
    expect(tabs).toEqual([refOf(A)])
  })

  it("leaves the dirty tabs of the project switched to alone when the undo lands", async () => {
    const A = { kind: "network", path: "a", projectId: "p1" } as const
    const B = { kind: "network", path: "b", projectId: "p1" } as const
    const R = { kind: "report", reportId: "r1", projectId: "p2" } as const
    useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
    useLayoutStore.getState().open(A)
    useLayoutStore.getState().open(B)
    turnOpenedBeside(B, A)
    useLayoutStore.getState().markTurn("p1", { sessionId: "s1", messageId: "a1" })
    useDialogStore.setState({ open: null })
    let p2Before: unknown
    http.route(
      UNDO_PATH("a1"),
      () => {
        useLayoutStore.setState({ activeProjectId: "p2" })
        useLayoutStore.getState().open(R)
        useLayoutStore.getState().markDirty("p2", refOf(R))
        p2Before = useLayoutStore.getState().projects.p2
        return undone
      },
      200,
    )
    setup({ messages: [userMessage("go", { id: "u1" }), turn("a1")] })

    await userEvent.click(await screen.findByRole("button", { name: "Undo turn" }))

    await waitFor(() => expect(marked()).toBe(false))
    expect(useDialogStore.getState().open).toBeNull()
    expect(useLayoutStore.getState().projects.p2).toBe(p2Before)
    expect(useLayoutStore.getState().projects.p2.dirty).toEqual({
      "report:r1": true,
    })
    const tabs = useLayoutStore
      .getState()
      .projects.p1.history.present.groups.flatMap((g) => g.tabs.map((t) => t.ref))
    expect(tabs).toEqual([refOf(A)])
  })
})
