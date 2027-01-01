import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ChangeCardPart } from "@/lib/api/types"
import { ME, PROJECT, type RecordedRequest } from "@/test/query-harness"
import { ScriptedEventSource, settledFrame } from "@/test/scripted-event-source"
import { refOf, useLayoutStore, type TabDescriptor } from "@/workspace"
import { TURNS_KEY } from "@/workspace/assistant-layout/controller"
import {
  MESSAGES_PATH,
  type TestMessage,
  assistantMessage,
  eventMessage,
  http,
  installChatPaneLifecycle,
  isSend,
  settled,
  setup,
  source,
  streamingMessage,
  userMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane", () => {
  it("shows every exchange of a multi-turn thread in full, with no collapse control", async () => {
    const reply = (id: string, text: string) =>
      assistantMessage({ id, parts: { version: 1, parts: [{ type: "text", text }] } })
    setup({
      messages: [
        userMessage("First question", { id: "u1" }),
        reply("a1", "First answer\n\nFirst detail"),
        userMessage("Second question", { id: "u2" }),
        reply("a2", "Second answer"),
      ],
    })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    for (const text of ["First question", "First answer", "First detail", "Second question"]) {
      expect(screen.getByText(text)).toBeTruthy()
    }
    expect(screen.queryByRole("button", { name: /collapse|expand/i })).toBeNull()
    expect(screen.queryByRole("button", { expanded: false })).toBeNull()
  })

  it("shows an empty session as the log over an unfocused composer, with no hero", async () => {
    setup({ messages: [] })

    expect(await screen.findByPlaceholderText(/ask/i)).not.toHaveFocus()
    expect(screen.getByRole("log")).toBeTruthy()
    expect(screen.queryByRole("heading")).toBeNull()
  })
})

describe("ChatPane markdown", () => {
  it("draws an image written as a workdir path from the project's workdir", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "![The proposed cable](figures/cable.png)\n" }],
          },
        }),
      ],
    })

    const image = await screen.findByAltText("The proposed cable")
    expect(image.getAttribute("src")).toBe("/api/v1/projects/p1/files/figures/cable.png?as=inline")
    expect(screen.queryByText(/Image blocked/)).toBeNull()
  })

  it("renders headings of three levels as headings with their text", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "# Alpha\n\n## Beta\n\n### Gamma\n" }],
          },
        }),
      ],
    })

    for (const [level, name] of [
      [1, "Alpha"],
      [2, "Beta"],
      [3, "Gamma"],
    ] as const) {
      expect(await screen.findByRole("heading", { level, name })).toBeDefined()
    }
  })

  it("renders a nested list as nested lists", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "- outer\n  - inner\n" }],
          },
        }),
      ],
    })

    const inner = await screen.findByText("inner")
    expect(inner.closest("ul")?.parentElement?.closest("ul")).not.toBeNull()
  })

  it("copies a code block from the keyboard and offers no download", async () => {
    const user = userEvent.setup()
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "```python\nn.statistics()\n```\n" }],
          },
        }),
      ],
    })

    const copy = await screen.findByRole("button", { name: "Copy Code" })
    for (let i = 0; i < 20 && document.activeElement !== copy; i++) await user.tab()
    expect(document.activeElement).toBe(copy)
    await user.keyboard("{Enter}")
    await waitFor(async () => expect(await navigator.clipboard.readText()).toBe("n.statistics()\n"))
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull()
  })
})

describe("ChatPane persisted turn states", () => {
  const REGENERATE = `${MESSAGES_PATH}/m2/regenerate`

  it("retries a failed last reply through regenerate, never re-posting the user text", async () => {
    http.route(REGENERATE, { message_id: "m3" }, 200)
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

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === REGENERATE)).toBe(true),
    )
    expect(http.requests.some(isSend)).toBe(false)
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
})

describe("ChatPane regenerate and versions", () => {
  const REGENERATE = `${MESSAGES_PATH}/a2/regenerate`
  const ACTIVE = `${MESSAGES_PATH}/a2/active-version`
  const reply = (id: string, text: string, over: Partial<TestMessage> = {}) =>
    assistantMessage({
      id,
      parts: { version: 1, parts: [{ type: "text", text }] },
      ...over,
    })
  /** Leaves matching requests unanswered, so their mutation stays pending. */
  const hangRequests = (match: (r: Request) => boolean) => {
    const real = globalThis.fetch
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      return match(request) ? new Promise<Response>(() => {}) : real(input, init)
    })
  }
  const thread = (last: Partial<TestMessage> = {}) => [
    userMessage("First question", { id: "u1" }),
    reply("a1", "First answer", { prompt_id: "u1" }),
    userMessage("Second question", { id: "u2" }),
    reply("a2", "Second answer", { prompt_id: "u2", ...last }),
  ]

  it("offers Regenerate only on the last completed reply", async () => {
    setup({ messages: thread() })

    expect(await screen.findByText("Second answer")).toBeTruthy()
    expect(screen.getAllByRole("button", { name: "Regenerate" })).toHaveLength(1)
  })

  it("regenerates the last reply and shows the new one once its frame replaces the old by prompt_id", async () => {
    let watchedAtPost: string | null = null
    http.route(
      REGENERATE,
      () => {
        watchedAtPost = localStorage.getItem(`${TURNS_KEY}:${ME.id}`)
        return { message_id: "a3" }
      },
      200,
    )
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.method === "POST" && r.path === REGENERATE)).toBe(true),
    )
    expect(http.requests.some(isSend)).toBe(false)
    expect(JSON.parse(watchedAtPost ?? "null")).toEqual({ s1: {} })

    // The new reply replaces the shown one for the same prompt, queued and live.
    act(() =>
      source().emit({
        event: "message",
        message: assistantMessage({ id: "a3", status: "queued", prompt_id: "u2" }),
      }),
    )
    await waitFor(() => expect(screen.queryByText("Second answer")).toBeNull())
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Previous version" })).toBeNull()
    expect(screen.getByText("First answer")).toBeTruthy()

    act(() => source().emit({ event: "text-delta", message_id: "a3", delta: "Third answer" }))
    expect(await screen.findByText("Third answer")).toBeTruthy()
  })

  it("hides Regenerate, disables the arrows and locks the composer while a regenerate is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && r.url.endsWith("/regenerate"))

    await userEvent.click(await screen.findByRole("button", { name: "Regenerate" }))

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
    expect(screen.getByPlaceholderText("Ask about your networks…")).toBeDisabled()
  })

  it("hides Regenerate and disables the arrows while a send is in flight", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await screen.findByRole("button", { name: "Regenerate" })
    hangRequests((r) => r.method === "POST" && new URL(r.url).pathname === MESSAGES_PATH)
    await userEvent.type(screen.getByPlaceholderText("Ask about your networks…"), "Hi{Enter}")

    await waitFor(() => expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull())
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
  })

  it("keeps the arrows mounted but disabled while a version switch is pending", async () => {
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    hangRequests((r) => r.method === "PUT" && r.url.endsWith("/active-version"))
    await userEvent.click(await screen.findByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled(),
    )
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    expect(screen.queryByRole("button", { name: "Regenerate" })).toBeNull()
  })

  it("steps to the previous version with a PUT and shows the reply its frame swaps in", async () => {
    http.route(ACTIVE, null, 204)
    setup({ messages: thread({ version_index: 2, version_count: 2 }) })
    await settled()

    expect(await screen.findByText("2/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Next version" })).toBeDisabled()
    await userEvent.click(screen.getByRole("button", { name: "Previous version" }))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PUT" && r.path === ACTIVE)?.body).toEqual({
        index: 1,
      }),
    )
    act(() =>
      source().emit({
        event: "message",
        message: reply("a2b", "Older answer", {
          prompt_id: "u2",
          version_index: 1,
          version_count: 2,
        }),
      }),
    )

    expect(await screen.findByText("Older answer")).toBeTruthy()
    expect(screen.queryByText("Second answer")).toBeNull()
    expect(screen.getByText("1/2")).toBeTruthy()
    expect(screen.getByRole("button", { name: "Previous version" })).toBeDisabled()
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
    commit: "aaa",
    parent: "bbb",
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
      `${TURNS_KEY}:${ME.id}`,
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
})
