import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { tabHref } from "@/workspace"
import { DataCard } from "./DataCard"
import type { DataFile } from "./data-card-model"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const WORKDIR = `/api/v1/projects/${PROJECT_ID}/workdir`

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
  ...over,
})

const mount = (f: DataFile, onOpenProducer?: (job: number) => void) =>
  renderApp(
    <DataCard file={f} runId="run-1" projectId={PROJECT_ID} onOpenProducer={onOpenProducer} />,
    { stub: http },
  )

describe("DataCard", () => {
  it("shows name, size, directory and gist for a ready file", () => {
    mount(file())
    expect(screen.getByText("costs.csv")).toBeInTheDocument()
    expect(screen.getByText("2.0 KB")).toBeInTheDocument()
    expect(screen.getByText("results")).toBeInTheDocument()
    expect(screen.getByText("Table")).toBeInTheDocument()
    expect(screen.getAllByText(/2\.0 KB/)).toHaveLength(1)
  })

  it("says not produced for a failed producer", () => {
    mount(file({ state: "not_produced", size: null }))
    expect(screen.getByText("not produced")).toBeInTheDocument()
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

  it("leaves other kinds inert", () => {
    mount(file())
    expect(screen.queryByRole("link", { name: "costs.csv" })).not.toBeInTheDocument()
  })

  it("holds Download only on a ready file", () => {
    const { unmount } = mount(file())
    expect(screen.getByRole("link", { name: /download/i })).toHaveAttribute(
      "href",
      `${WORKDIR}/results/costs.csv`,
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
