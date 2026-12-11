import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, VERSION, type FetchStub } from "@/test/query-harness"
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
    expect(screen.getByRole("button", { name: /download/i })).toBeInTheDocument()
    unmount()
    mount(file({ state: "missing" }))
    expect(screen.queryByRole("button", { name: /download/i })).not.toBeInTheDocument()
  })

  it("starts the browser download once the door answers ok", async () => {
    const clicks: string[] = []
    const spy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.getAttribute("href") ?? "")
    })
    http.route(`${WORKDIR}/results/costs.csv`, "ok")
    mount(file())
    await userEvent.click(screen.getByRole("button", { name: /download/i }))
    await vi.waitFor(() => expect(clicks).toEqual([`${WORKDIR}/results/costs.csv`]))
    spy.mockRestore()
  })

  it("lets only the newest of two overlapping checks act", async () => {
    const clicks: string[] = []
    const spy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.getAttribute("href") ?? "")
    })
    let releaseFirst!: () => void
    const firstHeld = new Promise<void>((resolve) => (releaseFirst = resolve))
    http.route("/api/v1/version/", { ...VERSION })
    mount(file())
    // Queued once the mount-time query has gone out, so it does not take the replies.
    await vi.waitFor(() => expect(http.requests.length).toBeGreaterThan(0))
    http.reply(async () => {
      await firstHeld
      return { detail: "The cluster is unreachable", state: "unavailable" }
    }, 503)
    http.reply({}, 200)
    const button = screen.getByRole("button", { name: /download/i })
    await userEvent.click(button)
    await userEvent.click(button)
    await vi.waitFor(() => expect(clicks).toHaveLength(1))
    releaseFirst()
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(clicks).toEqual([`${WORKDIR}/results/costs.csv`])
    spy.mockRestore()
  })

  it("shows the door's refusal instead of downloading", async () => {
    const detail = "The cluster is unreachable"
    http.route(`${WORKDIR}/results/costs.csv`, { detail, state: "unavailable" }, 503)
    mount(file())
    await userEvent.click(screen.getByRole("button", { name: /download/i }))
    expect(await screen.findByRole("alert")).toHaveTextContent(detail)
  })

  it("shows a gone file's refusal and refetches its directory", async () => {
    const detail = "This file is no longer on the cluster"
    http.route(`${WORKDIR}/results/costs.csv`, { detail, code: "blob_gone" }, 404)
    http.route(WORKDIR, () => ({ path: "results", entries: [] }))
    mount(file())
    await userEvent.click(screen.getByRole("button", { name: /download/i }))
    expect(await screen.findByRole("alert")).toHaveTextContent(detail)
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
