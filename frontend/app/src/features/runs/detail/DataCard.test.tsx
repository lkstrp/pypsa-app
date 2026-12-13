import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { tabHref } from "@/workspace"
import { DataCard } from "./DataCard"
import type { DataFile } from "./data-card-model"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const LINKS = `/api/v1/projects/${PROJECT_ID}/files/links`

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

  it("labels a file read from the current files, not the run's own version", () => {
    mount(file({ current: true }))
    expect(screen.getByText("current files")).toHaveAttribute(
      "title",
      expect.stringContaining("No version of this run is kept"),
    )
  })

  it("carries no current-files label on a file of the run's own version", () => {
    mount(file())
    expect(screen.queryByText("current files")).not.toBeInTheDocument()
  })

  it("says not produced for a failed producer", () => {
    mount(file({ state: "not_produced", size: null }))
    expect(screen.getByText("not produced")).toBeInTheDocument()
  })

  it("says no longer kept for a dropped run version, and opens the current file", async () => {
    http.route(LINKS, {
      items: [
        {
          url: "https://f.test/t/costs.csv",
          expires_at: "2030-01-01T00:00:00Z",
          source: "current",
          digest: null,
          size: 1,
        },
      ],
    })
    const clicks: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.href)
    })
    mount(file({ state: "gone", size: null }))
    expect(screen.getByText("no longer kept")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /open current file/i }))
    await vi.waitFor(() => expect(clicks).toEqual(["https://f.test/t/costs.csv"]))
    expect(http.last()?.body).toEqual({
      items: [{ path: "results/costs.csv", at: "", as: "download" }],
    })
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

  it("holds Download only on a ready file, and mints the link before downloading", async () => {
    http.route(LINKS, {
      items: [
        {
          url: "https://f.test/t/costs.csv",
          expires_at: "2030-01-01T00:00:00Z",
          source: "current",
          digest: null,
          size: 1,
        },
      ],
    })
    const clicks: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.href)
    })
    const { unmount } = mount(file())
    await userEvent.click(screen.getByRole("button", { name: /download/i }))
    await vi.waitFor(() => expect(clicks).toEqual(["https://f.test/t/costs.csv"]))
    expect(http.last()?.body).toEqual({
      items: [{ path: "results/costs.csv", at: "run:run-1", as: "download" }],
    })
    unmount()
    mount(file({ state: "missing" }))
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument()
  })

  it("offers the current file when the run's version is gone, and keeps it a download", async () => {
    http.route(LINKS, {
      items: [
        {
          path: "results/costs.csv",
          status: 404,
          code: "run_version_gone",
          detail: "gone",
        },
      ],
    })
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})
    mount(file())
    await userEvent.click(screen.getByRole("button", { name: /download/i }))
    http.route(LINKS, {
      items: [
        {
          url: "https://f.test/t/c",
          expires_at: "2030-01-01T00:00:00Z",
          source: "current",
          digest: null,
          size: 1,
        },
      ],
    })
    await userEvent.click(await screen.findByRole("button", { name: /open current file/i }))
    await vi.waitFor(() =>
      expect(http.last()?.body).toEqual({
        items: [{ path: "results/costs.csv", at: "", as: "download" }],
      }),
    )
  })

  it("keeps the current-file action on a gone card after the current-file request fails", async () => {
    http.route(LINKS, { detail: "unavailable" }, 503)
    mount(file({ state: "gone", size: null }))
    await userEvent.click(screen.getByRole("button", { name: /open current file/i }))
    await screen.findByText(/unavailable|try again|could not/i)
    expect(screen.getByRole("button", { name: /open current file/i })).toBeInTheDocument()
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
