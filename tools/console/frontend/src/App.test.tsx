/** A seam test over the router, query client and fetch stub. */
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { CONNECTIONS, stubEventSource, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { AppRoutes } from "./App"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/overview", { tiers: [], active: [], new_reports: 0, unlabelled_reviews: 0, sources: [] })
  stubEventSource()
  document.documentElement.classList.remove("dark")
})

function mount(path: string) {
  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AppRoutes />
    </Wrapper>,
  )
}

describe("AppRoutes", () => {
  it("renders the top bar links", () => {
    mount("/evals/batches")
    const nav = within(screen.getByRole("navigation", { name: "Main" }))
    expect(screen.getByText("Console")).toBeInTheDocument()
    expect(nav.getByRole("link", { name: "Overview" })).toHaveAttribute("href", "/")
    expect(nav.getByRole("link", { name: "Evals" })).toHaveAttribute("href", "/evals/batches")
    expect(nav.getByRole("link", { name: "Sessions" })).toHaveAttribute("href", "/sessions")
    expect(nav.getByRole("link", { name: "Inbox" })).toHaveAttribute("href", "/inbox")
    expect(nav.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings")
    expect(nav.getByRole("link", { name: "Evals" })).toHaveAttribute("aria-current", "page")
    expect(nav.getByRole("link", { name: "Overview" })).not.toHaveAttribute("aria-current")
  })

  it("marks the Evals item current on /evals/schedules", () => {
    mount("/evals/schedules")
    const nav = within(screen.getByRole("navigation", { name: "Main" }))
    expect(nav.getByRole("link", { name: "Evals" })).toHaveAttribute("aria-current", "page")
  })

  it("shows the Batches and Schedules sub-tabs under Evals only", () => {
    mount("/evals/schedules")
    const sub = within(screen.getByRole("navigation", { name: "Evals" }))
    expect(sub.getByRole("link", { name: "Batches" })).toHaveAttribute("href", "/evals/batches")
    expect(sub.getByRole("link", { name: "Schedules" })).toHaveAttribute("aria-current", "page")
  })

  it("has no Evals sub-tabs elsewhere", () => {
    mount("/")
    expect(screen.queryByRole("navigation", { name: "Evals" })).not.toBeInTheDocument()
  })

  it("renders the sessions page at /sessions", async () => {
    http.route("/api/sessions", [])
    mount("/sessions")
    expect(await screen.findByText(/no sessions yet/i)).toBeInTheDocument()
  })

  it("renders NotFound with the path and a link home on an unknown path", () => {
    mount("/nope/here")
    expect(screen.getByRole("heading", { name: /not found/i })).toBeInTheDocument()
    expect(screen.getByText("/nope/here")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /back to the overview/i })).toHaveAttribute("href", "/")
    expect(http.requests).toHaveLength(0)
  })

  it.each(["/evals/batches/..%2Fx", "/evals/batches/-bad", "/sessions/a%20b", "/inbox/.."])(
    "renders NotFound for %s and sends no request",
    (path) => {
      mount(path)
      expect(screen.getByRole("heading", { name: /not found/i })).toBeInTheDocument()
      expect(http.requests).toHaveLength(0)
    },
  )

  it("renders an error state with retry when a page's fetch fails", async () => {
    http.route("/api/sessions", { detail: "boom" }, 500)
    mount("/sessions")
    expect(await screen.findByText("boom")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument()
  })

  it.each([
    ["/inbox", "/api/inbox"],
    ["/inbox/f1", "/api/inbox/f1"],
    ["/settings", "/api/settings"],
    ["/sessions/s1", "/api/sessions/s1"],
  ])("renders an error state at %s when %s fails", async (path, api) => {
    http.route(api, { detail: "boom" }, 500)
    http.route("/api/sessions/s1/conversation", { session_id: "s1", level: "content", turns: [] })
    http.route("/api/settings/connections", CONNECTIONS)
    mount(path)
    expect(await screen.findByText("boom")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument()
  })

  it("toggles the theme and persists it", async () => {
    mount("/")
    await userEvent.click(screen.getByRole("button", { name: /switch to dark theme/i }))
    expect(document.documentElement).toHaveClass("dark")
    expect(localStorage.getItem("console-theme")).toBe("dark")
    await userEvent.click(screen.getByRole("button", { name: /switch to light theme/i }))
    expect(document.documentElement).not.toHaveClass("dark")
    expect(localStorage.getItem("console-theme")).toBe("light")
  })
})
