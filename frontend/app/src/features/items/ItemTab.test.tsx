/** The item tab of a chart and a table document, through the stage body that hosts it. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import type { DocumentResponse, TableRenderResponse } from "@/lib/api/types"
import { documentKeys } from "@/lib/api/queries"
import type { TableData } from "@/features/charts/compilers/types"
import { fixture, networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import { chartDoc, reportDoc, tableDoc, versionInfo } from "@/test/fixtures/documents"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { GroupBody } from "@/workspace/stage/GroupBody"
import { resolveSurface } from "@/workspace/stage/surface"

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption: vi.fn(),
    dispose: vi.fn(),
    getWidth: () => 0,
    getHeight: () => 0,
    resize: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    getDom: vi.fn(),
  })),
  registerMap: vi.fn(),
}))

const DOCS = "/api/v1/projects/p1/documents"

const TABLE: TableRenderResponse = {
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

let http: FetchStub

// The kind lazy-loads its tab; a cold import outlasts the first render's wait.
beforeAll(() => import("./ItemTab"), 30_000)

beforeEach(() => {
  http = stubFetch()
  routeProject(http, { ...PROJECT, id: "p1", effective_role: "editor" })
  http.route("/api/v1/charts/render", fixture("statistics.bar"))
  http.route("/api/v1/tables/render", TABLE)
})

function setup(doc: DocumentResponse) {
  http.route(doc.kind === "chart" ? `${DOCS}/c1` : `${DOCS}/t1`, doc)
  return renderApp(
    <GroupBody
      groupId="g"
      surface={resolveSurface({ kind: doc.kind, id: doc.id }, "p1")}
      onClose={vi.fn()}
      allow={() => false}
      gone={false}
      onGone={vi.fn()}
      sheet={{ open: false, onClose: vi.fn() }}
    />,
    { stub: http },
  )
}

const actions = () =>
  within(screen.getByRole("toolbar"))
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"))

const downloadReady = () =>
  waitFor(() => {
    const csv = screen.getByRole("button", { name: "Download CSV" }) as HTMLButtonElement
    expect(csv.disabled).toBe(false)
  })

describe("ItemTab", () => {
  it("draws a chart with its gist and header actions", async () => {
    setup(chartDoc())
    await downloadReady()
    expect(actions()).toEqual([
      "Adjust in chat",
      "Download PNG",
      "Download CSV",
      "About this chart",
      "Add to report",
    ])
    expect(screen.getByTitle("Network A, by carrier, GW")).toBeTruthy()
    expect(screen.queryByRole("table")).toBeNull()
  })

  it("names the default grouping of a statistic that states none", async () => {
    const definition = networkDefinition("statistics.bar", ["a.nc"])
    if (definition.source !== "statistics") throw new Error("not a statistic")
    const query = { ...definition.query, groupby: null }
    setup(chartDoc({ definition: { ...definition, query } }))
    expect(await screen.findByTitle("Network A, by carrier, GW")).toBeTruthy()
  })

  it("names the unit the chart's axis draws", async () => {
    const payload = fixture("statistics.bar")
    const data = payload.data as TableData
    http.route("/api/v1/charts/render", {
      ...payload,
      data: {
        ...data,
        rows: data.rows.map((row) => row.map((v) => (typeof v === "number" ? v * 1e3 : v))),
      },
    })
    setup(chartDoc())
    expect(await screen.findByTitle("Network A, by carrier, TW")).toBeTruthy()
  })

  it("keeps the CSV of a chart that cannot be drawn", async () => {
    const payload = fixture("statistics.bar")
    const data = payload.data as TableData
    http.route("/api/v1/charts/render", {
      ...payload,
      data: { ...data, columns: data.columns.map((name) => `${name}_gone`) },
    })
    setup(chartDoc())
    expect(await screen.findByRole("alert")).toHaveTextContent("the table has no column")
    await downloadReady()
    expect(screen.getByRole("button", { name: "Download PNG" })).toBeDisabled()
  })

  it("draws a table with its gist and no PNG", async () => {
    setup(tableDoc())
    await downloadReady()
    expect(actions()).toEqual([
      "Adjust in chat",
      "Download CSV",
      "About this table",
      "Add to report",
    ])
    expect(screen.getByRole("cell", { name: "wind" })).toBeTruthy()
    expect(screen.getByTitle("costs.csv, EUR")).toBeTruthy()
  })

  it("redraws when a new version is saved", async () => {
    const { client } = setup(tableDoc())
    await screen.findByRole("cell", { name: "wind" })
    http.route(`${DOCS}/t1`, tableDoc({ version: 2, file: "data/demand.csv" }))
    http.route("/api/v1/tables/render", { ...TABLE, rows: [["solar", 2]] })
    await client.invalidateQueries({ queryKey: documentKeys.details() })
    expect(await screen.findByRole("cell", { name: "solar" })).toBeTruthy()
    expect(screen.getByTitle("demand.csv, EUR")).toBeTruthy()
  })

  it("disables the CSV once a refetch of the drawn table fails", async () => {
    const { client } = setup(tableDoc())
    await downloadReady()
    http.route("/api/v1/tables/render", { detail: "Render failed" }, 500)
    await client.invalidateQueries({ queryKey: ["table-render"] })
    await screen.findByText("Render failed")
    const csv = screen.getByRole("button", { name: "Download CSV" }) as HTMLButtonElement
    expect(csv.disabled).toBe(true)
  })

  it("names a download after the document's current name", async () => {
    const user = userEvent.setup()
    URL.createObjectURL = vi.fn(() => "blob:csv")
    URL.revokeObjectURL = vi.fn()
    const downloads: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.download)
    })
    const { client } = setup(tableDoc())
    await downloadReady()
    http.route(`${DOCS}/t1`, { ...tableDoc({ caption: "New caption" }), name: "Renamed" })
    await client.invalidateQueries({ queryKey: documentKeys.details() })
    await screen.findByTitle("New caption")
    await user.click(screen.getByRole("button", { name: "Download CSV" }))
    expect(downloads).toEqual(["renamed.csv"])
  })

  it("shows the missing placeholder once the document is deleted", async () => {
    const { client } = setup(tableDoc())
    await screen.findByRole("cell", { name: "wind" })
    http.route(`${DOCS}/t1`, { detail: "Document not found" }, 404)
    await client.invalidateQueries({ queryKey: documentKeys.details() })
    expect(await screen.findByRole("button", { name: "Close tab" })).toBeTruthy()
    expect(screen.queryByRole("toolbar")).toBeNull()
  })

  it("shows the missing placeholder for a document of another kind", async () => {
    http.route(`${DOCS}/r1`, reportDoc())
    http.route(`${DOCS}/t1`, tableDoc())
    for (const id of ["r1", "t1"]) {
      const { unmount } = renderApp(
        <GroupBody
          groupId="g"
          surface={resolveSurface({ kind: "chart", id }, "p1")}
          onClose={vi.fn()}
          allow={() => false}
          gone={false}
          onGone={vi.fn()}
          sheet={{ open: false, onClose: vi.fn() }}
        />,
        { stub: http },
      )
      expect(await screen.findByRole("button", { name: "Close tab" })).toBeTruthy()
      unmount()
    }
  })

  it("rereads a table added to a report that already cites it", async () => {
    const user = userEvent.setup()
    const project = { ...PROJECT, id: "p1" }
    const report = reportDoc({ markdown: '::table{address="table:t1"}' })
    const contents = { ...EMPTY_CONTENTS, reports: [{ ...report, slug: "r1", network_paths: [] }] }
    routeProject(http, project, { contents })
    http.route(`${DOCS}/r1`, report)
    const { client } = setup({ ...tableDoc(), listed: false })
    await user.click(await screen.findByRole("button", { name: "Add to report" }))
    http.route(`${DOCS}/t1`, tableDoc())
    await user.click(await screen.findByRole("menuitem", { name: report.name }))
    await waitFor(() =>
      expect(client.getQueryData(documentKeys.detail("t1"))).toMatchObject({ listed: true }),
    )
  })

  it("restores a version from About and redraws", async () => {
    const user = userEvent.setup()
    http.route(`${DOCS}/t1/versions`, [versionInfo(2), versionInfo(1)])
    http.route(`${DOCS}/t1/versions/1/restore`, tableDoc({ version: 3, caption: "Restored" }))
    setup(tableDoc({ version: 2, caption: "Newest" }))
    await user.click(await screen.findByRole("button", { name: "About this table" }))
    await user.click(await screen.findByRole("button", { name: "Restore" }))
    await waitFor(() => expect(screen.getByTitle("Restored")).toBeTruthy())
  })
})
