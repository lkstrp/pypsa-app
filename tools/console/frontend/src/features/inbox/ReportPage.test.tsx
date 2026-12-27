/** The Report page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { AppRoutes } from "@/App"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"

type Detail = components["schemas"]["FeedbackDetail"]

const DETAIL: Detail = {
  id: "f1",
  received_at: "2026-02-01T10:00:00Z",
  service_name: "pypsa-app",
  trusted: true,
  kind: "bug",
  comment: "The map does not load after login",
  contact: "me@example.org",
  session_id: null,
  image_count: 2,
  seen: false,
  has_spans: false,
  reporter: "staff@example.org",
  status: "filed",
  issue: 42,
  note: "Tracked upstream",
  context: {
    service_name: "pypsa-app",
    mode: "server",
    app_version: "1.2.3",
    route: "/maps",
    user_agent: "TestAgent/1",
    user_hash: "u-9f3a",
  },
  diagnostics: {
    client_errors: [{ at: "2026-02-01T09:59:00Z", kind: "TypeError", message: "x is undefined" }],
    client_warnings: [{ at: "2026-02-01T09:59:10Z", kind: "warn", message: "tiles slow" }],
    api_failures: [{ at: "2026-02-01T09:59:30Z", method: "GET", path: "/api/maps", status: 500 }],
  },
  image_urls: ["/api/inbox/f1/images/0", "/api/inbox/f1/images/1"],
}

const SNAPSHOT_MESSAGE = {
  id: "m1",
  role: "assistant",
  status: "complete",
  parts: [{ type: "text", text: "snapshot hello" }],
  created_at: "2026-02-01T09:00:00Z",
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/inbox", [DETAIL])
  http.route("/api/inbox/f1", DETAIL)
})

function renderAt(path: string) {
  const Wrapper = wrapper(testQueryClient(), [path])
  render(
    <Wrapper>
      <AppRoutes />
    </Wrapper>,
  )
}

describe("Report page", () => {
  it("shows the facts, comment, contact, diagnostics and images, and stays unseen", async () => {
    renderAt("/inbox/f1")
    const list = await screen.findByLabelText("Facts")
    expect(within(list).getByText("bug")).toBeInTheDocument()
    expect(within(list).getByText("pypsa-app")).toBeInTheDocument()
    expect(within(list).getByText("trusted")).toBeInTheDocument()
    expect(within(list).getByText("1.2.3")).toBeInTheDocument()
    expect(within(list).getByText("u-9f3a")).toBeInTheDocument()
    expect(within(list).getByText("staff@example.org")).toBeInTheDocument()
    expect(within(list).getByText("filed")).toBeInTheDocument()
    expect(within(list).getByText("#42")).toBeInTheDocument()
    expect(within(list).getByText("Tracked upstream")).toBeInTheDocument()
    expect(within(list).queryByText("Origin")).not.toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Assistant" })).not.toBeInTheDocument()
    expect(screen.getByText("The map does not load after login")).toBeInTheDocument()
    expect(within(screen.getByRole("region", { name: "Contact" })).getByText("me@example.org")).toBeInTheDocument()
    expect(within(screen.getByRole("region", { name: "Client errors" })).getByText("x is undefined")).toBeInTheDocument()
    expect(within(screen.getByRole("region", { name: "Client warnings" })).getByText("tiles slow")).toBeInTheDocument()
    expect(within(screen.getByRole("region", { name: "API failures" })).getByText("/api/maps")).toBeInTheDocument()
    expect(within(screen.getByRole("region", { name: "Context" })).getByText("/maps")).toBeInTheDocument()
    const imgs = screen.getAllByRole("img")
    expect(imgs.map((i) => i.getAttribute("src"))).toEqual(["/api/inbox/f1/images/0", "/api/inbox/f1/images/1"])
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("shows a dash for a report without a user hash", async () => {
    http.route("/api/inbox/f1", { ...DETAIL, context: { ...DETAIL.context, user_hash: null } })
    renderAt("/inbox/f1")
    const list = await screen.findByLabelText("Facts")
    expect(within(list).getByText("User").nextElementSibling).toHaveTextContent("–")
  })

  it("shows the origin badge and the assistant section", async () => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      origin: "assistant",
      diagnostics: {
        ...DETAIL.diagnostics,
        assistant: {
          message_id: "6f0c1c2e-8a43-4f0e-9d53-0a1b2c3d4e5f",
          tool_calls: [
            { name: "run_query", args: '{"q":1}', error: null },
            { name: "open_map", args: "{}", error: "boom" },
          ],
        },
      },
    })
    renderAt("/inbox/f1")
    const list = await screen.findByLabelText("Facts")
    expect(within(list).getByText("Origin").nextElementSibling).toHaveTextContent("assistant")
    const section = screen.getByRole("region", { name: "Assistant" })
    expect(within(section).getByText("6f0c1c2e-8a43-4f0e-9d53-0a1b2c3d4e5f")).toBeInTheDocument()
    expect(within(section).getByText("run_query")).toBeInTheDocument()
    expect(within(section).getByText('{"q":1}')).toBeInTheDocument()
    expect(within(section).getByText("open_map")).toBeInTheDocument()
    expect(within(section).getByText("boom")).toBeInTheDocument()
  })

  it("shows the client environment", async () => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: {
        environment: {
          viewport: { width: 1280, height: 800, device_pixel_ratio: 2 },
          webgl: { webgl2: true, renderer: null },
          theme: "dark",
          project_id: "p1",
          network_id: null,
          map: { center: [13.4, 52.5], zoom: 5.5, layers: [{ id: "buses", type: "circle", visible: false }] },
          recent_routes: ["/a", "/maps"],
        },
      },
    })
    renderAt("/inbox/f1")
    const env = await screen.findByRole("region", { name: "Environment" })
    expect(within(env).getByText("1280×800 @2x")).toBeInTheDocument()
    expect(within(env).getByText("webgl2, renderer unknown")).toBeInTheDocument()
    expect(within(env).getByText("center 13.4, 52.5, zoom 5.5")).toBeInTheDocument()
    expect(within(env).getByText("buses (circle) hidden")).toBeInTheDocument()
    expect(within(env).getByText("/a → /maps")).toBeInTheDocument()
  })

  it("links Open session to the session when it has spans, and hides the snapshot", async () => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      session_id: "s9",
      has_spans: true,
      diagnostics: { snapshot: { messages: [SNAPSHOT_MESSAGE] } },
    })
    renderAt("/inbox/f1")
    const link = await screen.findByRole("link", { name: /open session/i })
    expect(link).toHaveAttribute("href", "/sessions/s9")
    expect(screen.queryByRole("region", { name: "Snapshot" })).not.toBeInTheDocument()
    expect(screen.queryByText("snapshot hello")).not.toBeInTheDocument()
  })

  it("renders the snapshot through MessageList when there are no spans", async () => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      session_id: "s9",
      has_spans: false,
      diagnostics: { snapshot: { messages: [SNAPSHOT_MESSAGE] } },
    })
    renderAt("/inbox/f1")
    expect(await screen.findByText("snapshot hello")).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /open session/i })).not.toBeInTheDocument()
  })

  it("names the commits of a change card", async () => {
    const card = { type: "change-card", files: [], parent: "a".repeat(40), commit: "b".repeat(40) }
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: { snapshot: { messages: [{ ...SNAPSHOT_MESSAGE, parts: [card] }] } },
    })
    renderAt("/inbox/f1")
    expect(await screen.findByText(/^0 files, a+ → b+$/)).toBeInTheDocument()
  })

  it("renders a change card that changed no files, with no commits", async () => {
    const card = { type: "change-card", files: [], parent: null, commit: null }
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: { snapshot: { messages: [{ ...SNAPSHOT_MESSAGE, parts: [card] }] } },
    })
    renderAt("/inbox/f1")
    expect(await screen.findByText("0 files")).toBeInTheDocument()
  })

  it("names a table a turn made", async () => {
    const table = { type: "table", project_id: "p1", address: "table:t1@1", title: "Costs" }
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: { snapshot: { messages: [{ ...SNAPSHOT_MESSAGE, parts: [table] }] } },
    })
    renderAt("/inbox/f1")
    expect(await screen.findByText("table: Costs")).toBeInTheDocument()
  })

  it("falls back to JSON when the snapshot is not a message list", async () => {
    http.route("/api/inbox/f1", { ...DETAIL, diagnostics: { snapshot: { messages: "nope", other: 1 } } })
    renderAt("/inbox/f1")
    expect(await screen.findByText(/"other": 1/)).toBeInTheDocument()
  })

  const MALFORMED_PARTS: [string, unknown, unknown][] = [
    ["a null part", [null], "complete"],
    ["a change-card without files", [{ type: "change-card" }], "complete"],
    ["an ask without questions", [{ type: "ask" }], "complete"],
    ["an answer with string values", [{ type: "answer", key: "k", values: "x" }], "complete"],
    ["an object as text", [{ type: "text", text: {} }], "complete"],
    ["a table without a title", [{ type: "table" }], "complete"],
    ["an object as tool name", [{ type: "tool-call", name: {} }], "complete"],
    ["an object status", [{ type: "text", text: "hi" }], {}],
  ]
  it.each(MALFORMED_PARTS)("falls back to JSON for %s", async (_label, parts, status) => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: { snapshot: { marker: 1, messages: [{ ...SNAPSHOT_MESSAGE, parts, status }] } },
    })
    renderAt("/inbox/f1")
    expect(await screen.findByText(/"marker": 1/)).toBeInTheDocument()
  })

  it("falls back to JSON for an empty message list", async () => {
    http.route("/api/inbox/f1", { ...DETAIL, diagnostics: { snapshot: { marker: 1, messages: [] } } })
    renderAt("/inbox/f1")
    expect(await screen.findByText(/"marker": 1/)).toBeInTheDocument()
  })

  it("PATCHes seen when Mark seen is clicked", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Mark seen" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    const patch = http.requests.find((r) => r.method === "PATCH")!
    expect(patch.path).toBe("/api/inbox/f1")
    expect(patch.body).toEqual({ seen: true })
  })

  it("shows a failed mark-seen below the header, not in the action row", async () => {
    renderAt("/inbox/f1")
    const button = await screen.findByRole("button", { name: "Mark seen" })
    http.reply({ detail: "seen failed" }, 500)
    await userEvent.click(button)
    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("seen failed")
    expect(screen.getByRole("main")).toContainElement(alert)
  })

  it("offers Mark unseen on a seen report", async () => {
    http.route("/api/inbox/f1", { ...DETAIL, seen: true })
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Mark unseen" }))
    await waitFor(() => expect(http.requests.find((r) => r.method === "PATCH")?.body).toEqual({ seen: false }))
  })

  it("asks before deleting, DELETEs only after confirming and returns to the list", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }))
    const dialog = await screen.findByRole("dialog")
    expect(http.requests.some((r) => r.method === "DELETE")).toBe(false)
    http.reply(null, 204)
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "DELETE")).toBe(true))
    expect(http.requests.find((r) => r.method === "DELETE")!.path).toBe("/api/inbox/f1")
    expect(await screen.findByRole("heading", { name: "Inbox" })).toBeInTheDocument()
  })

  it("sends nothing when the delete is cancelled", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    expect(http.requests.some((r) => r.method === "DELETE")).toBe(false)
  })

  it("clears a failed delete's error when the dialog is reopened", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }))
    const dialog = await screen.findByRole("dialog")
    http.reply({ detail: "delete failed" }, 500)
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }))
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("delete failed")
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }))
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    await userEvent.click(screen.getByRole("button", { name: "Delete" }))
    const reopened = await screen.findByRole("dialog")
    expect(within(reopened).queryByRole("alert")).not.toBeInTheDocument()
  })

  it("keeps the dialog open while the delete runs and still returns to the list", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }))
    const dialog = await screen.findByRole("dialog")
    const stubbed = globalThis.fetch
    let finish!: () => void
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      if (request.method !== "DELETE") return stubbed(input, init)
      return new Promise<Response>((resolve) => {
        finish = () => resolve(new Response(null, { status: 204 }))
      })
    })
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }))
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled())
    await userEvent.keyboard("{Escape}")
    expect(screen.getByRole("dialog")).toBeInTheDocument()
    finish()
    expect(await screen.findByRole("heading", { name: "Inbox" })).toBeInTheDocument()
  })

  it("shows the error state for an unknown report", async () => {
    http.route("/api/inbox/nope", { detail: "unknown report" }, 404)
    renderAt("/inbox/nope")
    expect(await screen.findByRole("alert")).toHaveTextContent(/unknown report/)
  })
})
