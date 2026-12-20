/** The Review queue page over the query harness. */
import { Route, Routes } from "react-router"
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { components } from "@/lib/api/schema"
import { SESSION_ROW, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { weekStart } from "@/lib/format"
import { ReviewPage } from "./ReviewPage"

type ReviewQueue = components["schemas"]["ReviewQueue"]

const QUEUE: ReviewQueue = {
  week: "2026-W51",
  total: 3,
  labelled: 1,
  items: [
    { row: { ...SESSION_ROW, id: "a", name: "alpha" }, picked_by: "random", labelled: true },
    { row: { ...SESSION_ROW, id: "b", name: "beta" }, picked_by: "random", labelled: false },
    { row: { ...SESSION_ROW, id: "c", name: "gamma" }, picked_by: "signal", labelled: false },
  ],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function renderPage() {
  const Wrapper = wrapper(testQueryClient(), ["/sessions/review"])
  render(
    <Wrapper>
      <Routes>
        <Route path="/sessions/review" element={<ReviewPage />} />
        <Route path="/sessions/:sessionId" element={<div data-testid="probe">session page</div>} />
      </Routes>
    </Wrapper>,
  )
}

describe("weekStart", () => {
  it("is the Monday of the ISO week", () => {
    expect(weekStart("2026-W51")).toBe("Dec 14, 2026")
    expect(weekStart("2026-W01")).toBe("Dec 29, 2025")
  })
})

describe("Review page", () => {
  it("renders the header counts and progress", async () => {
    http.route("/api/review", QUEUE)
    renderPage()
    expect(
      await screen.findByText("Week of Dec 14, 2026 · 3 sampled: 2 random, 1 by signal · 1 labelled"),
    ).toBeInTheDocument()
    const bar = screen.getByRole("progressbar", { name: "Labelled" })
    expect(bar).toHaveAttribute("aria-valuenow", "1")
    expect(bar).toHaveAttribute("aria-valuemax", "3")
  })

  it("marks each row labelled or open and opens the session on click", async () => {
    http.route("/api/review", QUEUE)
    const user = userEvent.setup()
    renderPage()
    const row = (await screen.findByText("alpha")).closest("tr")!
    expect(within(row).getByText("labelled")).toBeInTheDocument()
    expect(within(screen.getByText("beta").closest("tr")!).getByText("open")).toBeInTheDocument()
    await user.click(screen.getByText("gamma"))
    expect(await screen.findByTestId("probe")).toBeInTheDocument()
  })

  it("shows an empty state for a week with no sample", async () => {
    http.route("/api/review", { week: "2026-W51", total: 0, labelled: 0, items: [] })
    renderPage()
    expect(await screen.findByText("Nothing to review this week.")).toBeInTheDocument()
  })
})
