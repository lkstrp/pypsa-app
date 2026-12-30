import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { tabHref } from "@/workspace"
import { DataCard } from "./DataCard"
import type { DataFile } from "./data-card-model"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"

let http: FetchStub
beforeEach(() => {
  http = stubFetch()
})

const file = (over: Partial<DataFile> = {}): DataFile => ({
  path: "results/costs.csv",
  kind: "table",
  state: "ready",
  size: 2048,
  producer: 3,
  gist: "Table",
  current: false,
  directory: false,
  ...over,
})

const mount = (f: DataFile, onOpenProducer?: (job: number) => void) =>
  renderApp(
    <DataCard file={f} runId="run-1" projectId={PROJECT_ID} onOpenProducer={onOpenProducer} />,
    { stub: http },
  )

describe("DataCard", () => {
  it("shows name, size, directory and gist for a ready file, without a label", () => {
    mount(file())
    expect(screen.getByText("costs.csv")).toBeInTheDocument()
    expect(screen.getByText("2.0 KB")).toBeInTheDocument()
    expect(screen.getByText("results")).toBeInTheDocument()
    expect(screen.getByText("Table")).toBeInTheDocument()
    expect(screen.getAllByText(/2\.0 KB/)).toHaveLength(1)
    expect(screen.queryByText("current files")).not.toBeInTheDocument()
  })

  it("labels a file read from the current files, not the run's own version", () => {
    mount(file({ current: true }))
    expect(screen.getByText("current files")).toHaveAttribute(
      "title",
      expect.stringContaining("No version of this run is kept"),
    )
  })

  it("says not produced for a failed producer", () => {
    mount(file({ state: "not_produced", size: null }))
    expect(screen.getByText("not produced")).toBeInTheDocument()
  })

  it("draws an empty slot for a file whose directory was not read", () => {
    mount(file({ state: null, size: null }), () => {})
    expect(screen.getByText("costs.csv")).toBeInTheDocument()
    expect(screen.getByText("job 3")).toBeInTheDocument()
    expect(
      screen.queryByText(/not produced|pending|missing|no longer kept/),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("says no longer kept for a dropped run version, and links the current file", () => {
    mount(file({ state: "gone", size: null }))
    expect(screen.getByText("no longer kept")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: /open current file/i })).toHaveAttribute(
      "href",
      `/api/v1/projects/${PROJECT_ID}/files/results/costs.csv`,
    )
  })

  it("links a ready network card to its network tab", () => {
    mount(file({ path: "results/networks/base.record", kind: "network" }))
    const link = screen.getByRole("link", { name: "base.record" })
    expect(link).toHaveAttribute(
      "href",
      tabHref({
        kind: "network",
        path: "results/networks/base.record",
        projectId: PROJECT_ID,
      }),
    )
  })

  it("links a ready card of any other kind to its file tab, carrying the run", () => {
    mount(file())
    expect(screen.getByRole("link", { name: "costs.csv" })).toHaveAttribute(
      "href",
      `/projects/${PROJECT_ID}/files/results/costs.csv?run=run-1`,
    )
  })

  it.each(["missing", "gone", "pending", "not_produced"] as const)(
    "leaves a %s card without a file tab link",
    (state) => {
      mount(file({ state, size: null }))
      expect(screen.queryByRole("link", { name: "costs.csv" })).not.toBeInTheDocument()
    },
  )

  it("leaves a ready directory card without a file tab link", () => {
    mount(file({ path: "results/plots", directory: true }))
    expect(screen.queryByRole("link", { name: "plots" })).not.toBeInTheDocument()
  })

  it("holds Download only on a ready file, as a plain link to the run's version", () => {
    const { unmount } = mount(file())
    expect(screen.getByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      `/api/v1/projects/${PROJECT_ID}/files/results/costs.csv?at=run%3Arun-1&as=download`,
    )
    unmount()
    mount(file({ state: "missing" }))
    expect(screen.queryByRole("link", { name: /download/i })).not.toBeInTheDocument()
  })

  it("shows the producer chip only with onOpenProducer", async () => {
    const calls: number[] = []
    const { unmount } = mount(file())
    expect(screen.queryByText("job 3")).not.toBeInTheDocument()
    unmount()
    mount(file(), (j) => calls.push(j))
    await userEvent.click(screen.getByText("job 3"))
    expect(calls).toEqual([3])
  })
})
