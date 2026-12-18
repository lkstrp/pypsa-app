/** The Inbox page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { AppRoutes } from "@/App"
import { InboxPage } from "./InboxPage"
import type { components } from "@/lib/api/schema"
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub, type RecordedRequest } from "@/test/query-harness"

type Row = components["schemas"]["FeedbackRow"]

const ROW: Row = {
  id: "f1",
  received_at: "2026-02-01T10:00:00Z",
  service_name: "pypsa-app",
  trusted: true,
  kind: "bug",
  comment: "The map does not load after login",
  contact: null,
  session_id: "s1",
  image_count: 0,
  seen: false,
  has_spans: true,
  reporter: "staff@example.org",
  status: "filed",
  issue: 42,
  note: "Tracked upstream",
}
const ROW_2: Row = {
  ...ROW,
  id: "f2",
  service_name: "other-app",
  trusted: false,
  kind: "idea",
  comment: "Please add dark mode",
  session_id: "s2",
  seen: true,
  has_spans: false,
  origin: "assistant",
  reporter: null,
  status: "untriaged",
  issue: null,
  note: null,
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route(
    "/api/inbox",
    (r: RecordedRequest) => {
      const params = new URL(r.url).searchParams
      const kind = params.get("kind")
      const source = params.get("service_name")
      const status = params.get("status")
      return [ROW, ROW_2].filter(
        (x) => (!kind || x.kind === kind) && (!source || x.service_name === source) && (!status || x.status === status),
      )
    },
    200,
  )
})

function Location() {
  const { pathname, search } = useLocation()
  return <output data-testid="location">{pathname + search}</output>
}

function renderAt(path: string, client = testQueryClient()) {
  const Wrapper = wrapper(client, [path])
  render(
    <Wrapper>
      <AppRoutes />
      <Location />
    </Wrapper>,
  )
}

const rowOf = async (text: string) => (await screen.findByText(text)).closest("tr")!
const filteredRequests = (param: string) =>
  http.requests.filter((r) => r.path === "/api/inbox" && new URL(r.url).searchParams.has(param))

describe("Inbox page", () => {
  it("renders the columns", async () => {
    renderAt("/inbox")
    expect(await screen.findByRole("heading", { name: "Inbox" })).toBeInTheDocument()
    const first = await rowOf("The map does not load after login")
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent)
    expect(headers).toEqual([
      "New",
      "Kind",
      "Source",
      "Trust",
      "Reporter",
      "Status",
      "Issue",
      "Note",
      "Received",
      "Session",
      "Comment",
    ])
    expect(within(first).getByText("bug")).toBeInTheDocument()
    expect(within(first).getByText("pypsa-app")).toBeInTheDocument()
    expect(within(first).getByText("trusted")).toBeInTheDocument()
    expect(within(first).getByText("2026-02-01 10:00:00")).toBeInTheDocument()
  })

  it("shows the reporter, status, issue and note", async () => {
    renderAt("/inbox")
    const first = await rowOf("The map does not load after login")
    expect(within(first).getByText("staff@example.org")).toBeInTheDocument()
    expect(within(first).getByText("filed")).toBeInTheDocument()
    expect(within(first).getByText("#42")).toBeInTheDocument()
    expect(within(first).getByText("Tracked upstream")).toHaveAttribute("title", "Tracked upstream")
    const second = await rowOf("Please add dark mode")
    expect(within(second).getByText("untriaged")).toBeInTheDocument()
    expect(within(second).queryByText(/#\d/)).not.toBeInTheDocument()
  })

  it("marks only unseen reports as new", async () => {
    renderAt("/inbox")
    expect(within(await rowOf("The map does not load after login")).getByText("new")).toBeInTheDocument()
    expect(within(await rowOf("Please add dark mode")).queryByText("new")).not.toBeInTheDocument()
  })

  it("marks only assistant-origin reports with an assistant marker under Source", async () => {
    renderAt("/inbox")
    const row = await rowOf("Please add dark mode")
    const source = screen.getAllByRole("columnheader").findIndex((h) => h.textContent === "Source")
    expect(within(row).getAllByRole("cell")[source]).toContainElement(within(row).getByText("assistant"))
    expect(within(await rowOf("The map does not load after login")).queryByText("assistant")).not.toBeInTheDocument()
  })

  it("links the session only for a report whose session has spans", async () => {
    renderAt("/inbox")
    const link = within(await rowOf("The map does not load after login")).getByRole("link", { name: "Open session" })
    expect(link).toHaveAttribute("href", "/sessions/s1")
    expect(within(await rowOf("Please add dark mode")).queryByRole("link")).not.toBeInTheDocument()
  })

  it("opens the session from its link, not the report", async () => {
    const Wrapper = wrapper(testQueryClient(), ["/inbox"])
    render(
      <Wrapper>
        <Routes>
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="*" element={null} />
        </Routes>
        <Location />
      </Wrapper>,
    )
    const row = await rowOf("The map does not load after login")
    await userEvent.click(within(row).getByRole("link", { name: "Open session" }))
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/sessions\/s1$/))
  })

  it("opens the report when its row is clicked", async () => {
    http.route("/api/inbox/f2", { detail: "unknown report" }, 404)
    renderAt("/inbox")
    await userEvent.click(await screen.findByText("Please add dark mode"))
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent(/^\/inbox\/f2$/))
  })

  it("sends the picked kind and writes it to the URL", async () => {
    renderAt("/inbox")
    await screen.findByText("Please add dark mode")
    await userEvent.click(screen.getByRole("combobox", { name: "Kind" }))
    await userEvent.click(await screen.findByRole("option", { name: "idea" }))
    await waitFor(() => expect(filteredRequests("kind").at(-1)?.url).toContain("kind=idea"))
    expect(screen.getByTestId("location")).toHaveTextContent("/inbox?kind=idea")
    await waitFor(() => expect(screen.queryByText("The map does not load after login")).not.toBeInTheDocument())
  })

  it("sends the picked source as service_name and writes it to the URL", async () => {
    renderAt("/inbox")
    await screen.findByText("Please add dark mode")
    await userEvent.click(screen.getByRole("combobox", { name: "Source" }))
    await userEvent.click(await screen.findByRole("option", { name: "other-app" }))
    await waitFor(() => expect(filteredRequests("service_name").at(-1)?.url).toContain("service_name=other-app"))
    expect(screen.getByTestId("location")).toHaveTextContent("/inbox?source=other-app")
  })

  it("sends the picked status and writes it to the URL", async () => {
    renderAt("/inbox")
    await screen.findByText("Please add dark mode")
    await userEvent.click(screen.getByRole("combobox", { name: "Status" }))
    await userEvent.click(await screen.findByRole("option", { name: "untriaged" }))
    await waitFor(() => expect(filteredRequests("status").at(-1)?.url).toContain("status=untriaged"))
    expect(screen.getByTestId("location")).toHaveTextContent("/inbox?status=untriaged")
    await waitFor(() => expect(screen.queryByText("The map does not load after login")).not.toBeInTheDocument())
  })

  it("arrives already filtered from a URL with ?kind=idea", async () => {
    renderAt("/inbox?kind=idea")
    expect(await screen.findByText("Please add dark mode")).toBeInTheDocument()
    expect(screen.queryByText("The map does not load after login")).not.toBeInTheDocument()
    expect(filteredRequests("kind").every((r) => r.url.includes("kind=idea"))).toBe(true)
    expect(screen.getByRole("combobox", { name: "Kind" })).toHaveTextContent("idea")
  })

  it("keeps the loaded list when a refetch fails", async () => {
    const client = testQueryClient()
    renderAt("/inbox", client)
    await screen.findByText("The map does not load after login")
    http.route("/api/inbox", { detail: "boom" }, 500)
    await refetchAll(client)
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByText("The map does not load after login")).toBeInTheDocument()
  })
})
