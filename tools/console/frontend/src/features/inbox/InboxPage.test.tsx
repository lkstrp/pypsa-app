/** Seam test for the Inbox pages over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { AppRoutes } from "@/App"
import type { components } from "@/lib/api/schema"
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub, type RecordedRequest } from "@/test/query-harness"

type Row = components["schemas"]["FeedbackRow"]
type Detail = components["schemas"]["FeedbackDetail"]

const ROW: Row = {
  id: "f1",
  received_at: "2026-02-01T10:00:00Z",
  service_name: "pypsa-app",
  trusted: true,
  kind: "bug",
  comment: "The map does not load after login",
  contact: null,
  session_id: null,
  image_count: 0,
  seen: false,
}
const ROW_2: Row = {
  ...ROW,
  id: "f2",
  service_name: "other-app",
  trusted: false,
  kind: "idea",
  comment: "Please add dark mode",
  seen: true,
}

const DETAIL: Detail = {
  ...ROW,
  contact: "me@example.org",
  image_count: 2,
  context: {
    service_name: "pypsa-app",
    mode: "server",
    app_version: "1.2.3",
    route: "/maps",
    user_agent: "TestAgent/1",
  },
  diagnostics: {
    client_errors: [{ at: "2026-02-01T09:59:00Z", kind: "TypeError", message: "x is undefined" }],
    api_failures: [{ at: "2026-02-01T09:59:30Z", method: "GET", path: "/api/maps", status: 500 }],
  },
  has_spans: false,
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
  http.route("/api/inbox", (r: RecordedRequest) => {
    const kind = new URL(r.url).searchParams.get("kind")
    return kind ? [ROW, ROW_2].filter((x) => x.kind === kind) : [ROW, ROW_2]
  }, 200)
  http.route("/api/inbox/f1", DETAIL)
})

function renderAt(path: string, client = testQueryClient()) {
  const Wrapper = wrapper(client, [path])
  render(
    <Wrapper>
      <AppRoutes />
    </Wrapper>,
  )
}

describe("Inbox list", () => {
  it("keeps the loaded list when a refetch fails", async () => {
    const client = testQueryClient()
    renderAt("/inbox", client)
    await screen.findByText("The map does not load after login")
    http.route("/api/inbox", { detail: "boom" }, 500)
    await refetchAll(client)
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByText("The map does not load after login")).toBeInTheDocument()
  })

  it("lists reports with new badge, kind, service and comment start", async () => {
    renderAt("/inbox")
    const first = (await screen.findByText("The map does not load after login")).closest("tr")!
    expect(within(first).getByText("new")).toBeInTheDocument()
    expect(within(first).getByText("bug")).toBeInTheDocument()
    expect(within(first).getByText("pypsa-app")).toBeInTheDocument()
    expect(within(first).getByText("trusted")).toBeInTheDocument()
    const second = screen.getByText("Please add dark mode").closest("tr")!
    expect(within(second).queryByText("new")).not.toBeInTheDocument()
  })

  it("requests the filtered list when a kind is picked", async () => {
    renderAt("/inbox")
    await screen.findByText("Please add dark mode")
    await userEvent.click(screen.getByRole("combobox", { name: "Kind" }))
    await userEvent.click(await screen.findByRole("option", { name: "idea" }))
    await waitFor(() => expect(http.requests.some((r) => r.url.includes("kind=idea"))).toBe(true))
    await waitFor(() => expect(screen.queryByText("The map does not load after login")).not.toBeInTheDocument())
  })
})

describe("Inbox detail", () => {
  it("shows comment, contact, context, images and diagnostics, and stays unseen", async () => {
    renderAt("/inbox/f1")
    expect(await screen.findByText("The map does not load after login")).toBeInTheDocument()
    expect(screen.getByText("me@example.org")).toBeInTheDocument()
    expect(screen.getByText("/maps")).toBeInTheDocument()
    expect(screen.getByText("x is undefined")).toBeInTheDocument()
    expect(screen.getByText("/api/maps")).toBeInTheDocument()
    const imgs = screen.getAllByRole("img")
    expect(imgs.map((i) => i.getAttribute("src"))).toEqual(["/api/inbox/f1/images/0", "/api/inbox/f1/images/1"])
    expect(http.requests.some((r) => r.method === "PATCH")).toBe(false)
  })

  it("shows the client environment and warnings", async () => {
    http.route("/api/inbox/f1", {
      ...DETAIL,
      diagnostics: {
        ...DETAIL.diagnostics,
        client_warnings: [{ at: "2026-02-01T09:59:10Z", kind: "warn", message: "tiles slow" }],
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
    const warnings = screen.getByRole("region", { name: "Client warnings" })
    expect(within(warnings).getByText("tiles slow")).toBeInTheDocument()
  })

  it("links to the session only when it has spans", async () => {
    http.route("/api/inbox/f1", { ...DETAIL, session_id: "s9", has_spans: true })
    renderAt("/inbox/f1")
    const link = await screen.findByRole("link", { name: /open session/i })
    expect(link).toHaveAttribute("href", "/sessions/s9")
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

  it("PATCHes seen when the toggle is clicked", async () => {
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("switch", { name: "Seen" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "PATCH")).toBe(true))
    const patch = http.requests.find((r) => r.method === "PATCH")!
    expect(patch.path).toBe("/api/inbox/f1")
    expect(patch.body).toEqual({ seen: true })
  })

  it("DELETEs after confirming and returns to the list", async () => {
    http.route("/api/inbox/f1", DETAIL)
    renderAt("/inbox/f1")
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }))
    const dialog = await screen.findByRole("dialog")
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }))
    await waitFor(() => expect(http.requests.some((r) => r.method === "DELETE")).toBe(true))
    expect(http.requests.find((r) => r.method === "DELETE")!.path).toBe("/api/inbox/f1")
    expect(await screen.findByText("Please add dark mode")).toBeInTheDocument()
  })
})
