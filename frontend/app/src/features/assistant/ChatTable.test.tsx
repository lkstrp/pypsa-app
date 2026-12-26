/** `ChatTable` in isolation, a `table` part's pinned address drawn with its actions. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { documentKeys } from "@/lib/api/queries"
import type { DocumentResponse, TablePart, TableRenderResponse } from "@/lib/api/types"
import { tableDoc } from "@/test/fixtures/documents"
import { EMPTY_CONTENTS, PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { focusedRef, refOf, useLayoutStore } from "@/workspace"
import { useActiveSessions } from "./sessions"
import { ChatProjectContext, ChatSessionContext } from "./chat-project"
import { ChatTable } from "./ChatTable"

const downloadCsv = vi.hoisted(() => vi.fn())
vi.mock("@/features/charts", async (original) => ({
  ...(await original<typeof import("@/features/charts")>()),
  downloadCsv,
}))

const DOCS = "/api/v1/projects/p1/documents"
const PART: TablePart = {
  type: "table",
  project_id: "p1",
  address: "table:t1@1",
  title: "Costs by carrier",
}

const RENDERED: TableRenderResponse = {
  title: "Costs",
  columns: [
    { name: "carrier", numeric: false },
    { name: "cost", numeric: true },
  ],
  rows: [["wind", 1]],
  total_rows: 1,
  unit: "EUR",
  networks: [],
  notes: [],
}

const PINNED = { ...tableDoc({ file: "data/first.csv" }), listed: false }
const CURRENT = { ...tableDoc({ version: 2, file: "data/later.csv" }), listed: false }

beforeEach(() => {
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useLayoutStore.getState().setActiveProject("p1")
  useActiveSessions.setState({ pendingMessage: {} })
})
afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

function mount(current: DocumentResponse = CURRENT) {
  const http = stubFetch()
  routeProject(
    http,
    { ...PROJECT, id: "p1", effective_role: "editor" },
    {
      contents: {
        ...EMPTY_CONTENTS,
        reports: [{ id: "rep1", name: "Summary", updated_at: "2026-08-01T10:00:00Z" } as never],
      },
    },
  )
  http.route(`${DOCS}/t1`, (req: { url: string }) =>
    new URL(req.url).searchParams.get("version") === "1" ? PINNED : current,
  )
  http.route(`${DOCS}/t1/keep`, { ...current, listed: true })
  http.route("/api/v1/tables/render", RENDERED)
  http.route("/api/v1/projects/p1/uses", [])
  const view = renderApp(
    <ChatProjectContext.Provider value="p1">
      <ChatSessionContext.Provider value="s1">
        <ChatTable part={PART} />
      </ChatSessionContext.Provider>
    </ChatProjectContext.Provider>,
    { stub: http },
  )
  return { ...view, http }
}

const renderedFiles = (http: ReturnType<typeof stubFetch>) =>
  http.requests
    .filter((r) => r.path === "/api/v1/tables/render")
    .map((r) => (r.body as { definition: { files: string[] } }).definition.files[0])

describe("ChatTable", () => {
  it("opens the table's item tab", async () => {
    mount()
    await userEvent.click(await screen.findByRole("button", { name: "Open as tab" }))

    expect(focusedRef(useLayoutStore.getState())).toEqual(
      refOf({ kind: "table", projectId: "p1", id: "t1" }),
    )
  })

  it("stays on its pinned version after an adjustment", async () => {
    const { http, client } = mount()
    await screen.findByText("wind")

    await act(() => client.invalidateQueries({ queryKey: documentKeys.detail("t1") }))
    await waitFor(() => expect(client.isFetching()).toBe(0))

    expect(new Set(renderedFiles(http))).toEqual(new Set(["data/first.csv"]))
  })

  it("asks to adjust the pinned address", async () => {
    mount()
    await userEvent.click(await screen.findByRole("button", { name: "Adjust in chat" }))
    await userEvent.type(screen.getByLabelText("What to change"), "add a column")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    expect(useActiveSessions.getState().pendingMessage.p1).toBe(
      'Adjust the table "Costs by carrier" (table table:t1@1): add a column',
    )
  })

  it("downloads the drawn rows as CSV", async () => {
    mount()
    const button = await screen.findByRole("button", { name: "Download CSV" })
    await waitFor(() => expect(button).toBeEnabled())
    await userEvent.click(button)

    expect(downloadCsv).toHaveBeenCalledWith(
      { columns: ["carrier", "cost"], rows: [["wind", 1]] },
      "Costs by carrier",
    )
  })

  it.each([
    ["an older version pinned", CURRENT, '::table{address="table:t1@1"}'],
    ["the newest version unpinned", PINNED, '::table{address="table:t1"}'],
  ])("adds %s to a report", async (_, current, line) => {
    const { http } = mount(current)
    http.route(`${DOCS}/rep1`, (req: { method: string }) => ({
      id: "rep1",
      kind: "report",
      name: "Summary",
      project_id: "p1",
      body: { markdown: req.method === "PUT" ? line : "" },
      version: { number: 1 },
    }))
    await screen.findByText("wind")
    await userEvent.click(await screen.findByRole("button", { name: "Add to report" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Summary" }))

    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PUT")?.body).toMatchObject({
        body: { markdown: line },
      }),
    )
  })

  it("keeps an unlisted table", async () => {
    const { http } = mount()
    await userEvent.click(await screen.findByRole("button", { name: "Keep table" }))

    expect(await screen.findByText("Kept")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Keep table" })).not.toBeInTheDocument()
    expect(http.requests.some((r) => r.path === `${DOCS}/t1/keep`)).toBe(true)
  })

  it("says a deleted table is missing", async () => {
    const { http } = mount()
    http.route(`${DOCS}/t1`, { detail: "Document not found" }, 404)

    expect(await screen.findByText("Missing table")).toBeInTheDocument()
    expect(screen.getByText("Document not found")).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })
})
