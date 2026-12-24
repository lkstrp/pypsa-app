import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { ChartRenderResponse } from "@/lib/api/types"
import { fixture, networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { InsertChartDialog } from "./InsertChartDialog"

vi.mock("@/features/assistant", () => ({ requestNewChat: vi.fn() }))

const GOOD = `::chart{source="statistics" form="bar" networks='["a.record"]'}`

const ID = "4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
const DEFINITION = networkDefinition("statistics.bar", ["a.record"])
const RENDERED: ChartRenderResponse = {
  ...fixture("statistics.bar"),
  definition: DEFINITION,
  networks: [{ id: "a.record", name: "Base case" }],
  title: "Capacity by carrier",
}

function mount(http: FetchStub = stubFetch()) {
  const insert = vi.fn()
  const onOpenChange = vi.fn()
  const view = renderApp(
    <InsertChartDialog projectId="p1" insert={insert} open onOpenChange={onOpenChange} />,
    { stub: http },
  )
  return { insert, onOpenChange, http, ...view }
}

/** A server that draws the definition and stores the chart document. */
function routeChartCreate() {
  const http = stubFetch()
  http.route("/api/v1/charts/render", RENDERED)
  http.route("/api/v1/projects/p1/documents", () => ({
    id: ID,
    kind: "chart",
    address: `chart:${ID}`,
    name: "Capacity by carrier",
    slug: null,
    listed: true,
    project_id: "p1",
    effective_role: "editor",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    body: { definition: DEFINITION, caption: null },
    version: {
      number: 1,
      name: null,
      author_id: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  }))
  return http
}

async function insertPasted(line: string) {
  await userEvent.click(screen.getByLabelText("Chart directive"))
  await userEvent.paste(line)
  await userEvent.click(screen.getByRole("button", { name: "Insert" }))
}

const created = (http: FetchStub) =>
  http.requests.filter((r) => r.method === "POST" && r.path === "/api/v1/projects/p1/documents")

describe("InsertChartDialog", () => {
  it("takes a citing line without the id of the line it was copied from", async () => {
    const { insert, onOpenChange, http } = mount()
    await insertPasted(`::chart{address="chart:${ID}@2" id="c0" title="Pinned"}`)
    expect(insert).toHaveBeenCalledWith(`::chart{address="chart:${ID}@2" title="Pinned"}`)
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(created(http)).toHaveLength(0)
  })

  it("creates the chart of an inline line and inserts its citation", async () => {
    const { insert, onOpenChange, http } = mount(routeChartCreate())
    await insertPasted(GOOD)
    await waitFor(() => expect(insert).toHaveBeenCalledWith(`::chart{address="chart:${ID}"}`))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(created(http).map((r) => r.body)).toEqual([
      {
        kind: "chart",
        body: { definition: expect.objectContaining({ form: "bar" }), caption: null },
      },
    ])
  })

  it("names the chart by the line's title and keeps the frame on the citation", async () => {
    const { insert, http } = mount(routeChartCreate())
    await insertPasted(GOOD.replace(/}$/, ' title="Mine" caption="Why"}'))
    await waitFor(() =>
      expect(insert).toHaveBeenCalledWith(
        `::chart{address="chart:${ID}" title="Mine" caption="Why"}`,
      ),
    )
    expect(created(http)[0].body).toMatchObject({ name: "Mine", body: { caption: "Why" } })
  })

  it("says why a chart could not be created, and inserts nothing", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)
    http.route("/api/v1/projects/p1/documents", { detail: "a.record is no record here" }, 422)
    const { insert, onOpenChange } = mount(http)
    await insertPasted(GOOD)
    expect(await screen.findByRole("alert")).toHaveTextContent("a.record is no record here")
    expect(insert).not.toHaveBeenCalled()
    expect(onOpenChange).not.toHaveBeenCalled()
  })

  it("inserts nothing once the dialog was closed while creating", async () => {
    const { insert, http, unmount } = mount(routeChartCreate())
    await userEvent.click(screen.getByLabelText("Chart directive"))
    await userEvent.paste(GOOD)
    // Fired and closed in one tick, so the create is still on its way.
    fireEvent.click(screen.getByRole("button", { name: "Insert" }))
    unmount()
    await waitFor(() => expect(created(http)).toHaveLength(1))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(insert).not.toHaveBeenCalled()
  })

  it("refuses an incomplete one, naming what is missing", async () => {
    const { insert } = mount()
    await userEvent.click(screen.getByLabelText("Chart directive"))
    await userEvent.paste(`::chart{source="statistics" form="bar"}`)
    await userEvent.click(screen.getByRole("button", { name: "Insert" }))
    expect(screen.getByRole("alert")).toHaveTextContent(
      "This chart's definition is incomplete: no networks",
    )
    expect(insert).not.toHaveBeenCalled()
  })

  it("refuses a line that is no directive at all", async () => {
    const { insert } = mount()
    await userEvent.click(screen.getByLabelText("Chart directive"))
    await userEvent.paste("hello")
    await userEvent.click(screen.getByRole("button", { name: "Insert" }))
    expect(screen.getByRole("alert")).toHaveTextContent("not a ::chart{...} directive")
    expect(insert).not.toHaveBeenCalled()
  })
})
