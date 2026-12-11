/**
 * The workdir browser loads one directory per query and mounts a directory's
 * query only while it is expanded. What is pinned here is that laziness, no
 * child request until a directory opens and no polling of a closed one, plus
 * the per-directory error state, that every file offers only Download (a
 * network file converts on its own, so there is nothing to promote),
 * click-driven expansion held locally by each mounted tree, and the empty states.
 */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  apiRequests,
  renderApp,
  stubFetch,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import type { WorkdirEntry } from "@/lib/api/types"
import { WorkdirTree } from "./WorkdirTree"

const PROJECT_ID = "11111111-1111-1111-1111-111111111111"
const WORKDIR = `/api/v1/projects/${PROJECT_ID}/workdir`

let http: FetchStub

const nameOf = (path: string) => path.split("/").at(-1) ?? path

const file = (path: string, size: number, extra: Partial<WorkdirEntry> = {}): WorkdirEntry => ({
  name: nameOf(path),
  path,
  kind: "file",
  size,
  ...extra,
})

const dir = (path: string, extra: Partial<WorkdirEntry> = {}): WorkdirEntry => ({
  name: nameOf(path),
  path,
  kind: "dir",
  size: null,
  ...extra,
})

/** Stub the workdir route per directory. The harness matches on pathname only. */
const routeDirs = (byPath: Record<string, WorkdirEntry[]>) =>
  http.route(WORKDIR, (request: RecordedRequest) => {
    const path = new URL(request.url).searchParams.get("path") ?? ""
    return { path, entries: byPath[path] ?? [] }
  })

const dirRequests = (path: string) =>
  apiRequests(http).filter(
    (r) => r.path === WORKDIR && (new URL(r.url).searchParams.get("path") ?? "") === path,
  )

/** The door route for one file or folder, answering `body` with `status`. */
const routeDownload = (path: string, body: unknown, status: number) =>
  http.route(`${WORKDIR}/${path}`, body, status)

const downloadRequests = (path: string) =>
  apiRequests(http).filter((r) => r.path === `${WORKDIR}/${path}`)

/** Open the row's menu and pick its download item. */
const clickDownload = async (name: string, item: RegExp = /^download$/i) => {
  await userEvent.click(within(screen.getByTitle(name)).getByRole("button", { name: /actions/i }))
  await userEvent.click(await screen.findByRole("menuitem", { name: item }))
}

let anchorClicks: string[]

const mount = (props: { live?: boolean } = {}) => {
  return renderApp(<WorkdirTree projectId={PROJECT_ID} {...props} />, { stub: http })
}

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
  anchorClicks = []
  // jsdom cannot download, so record the href the browser was handed.
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    anchorClicks.push(new URL(this.href).pathname)
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe("WorkdirTree", () => {
  it("renders the root with directories collapsed and no child requests", async () => {
    routeDirs({
      "": [dir("results"), file("config.yaml", 100)],
      results: [file("results/base.nc", 2048)],
    })
    mount()

    expect(await screen.findByText("results")).toBeInTheDocument()
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(0)
  })

  it("lays out file and folder rows alike, so their names line up", async () => {
    routeDirs({ "": [dir("results"), file("config.yaml", 100)] })
    mount()
    await screen.findByText("results")

    const slots = (title: string) =>
      Array.from(screen.getByTitle(title).children).map(
        (el) => el.getAttribute("data-slot") ?? el.tagName,
      )
    expect(slots("results").slice(0, 3)).toEqual(["row-leading", "item-media", "item-content"])
    expect(slots("config.yaml").slice(0, 3)).toEqual(slots("results").slice(0, 3))
  })

  it("opening a directory fetches it once and renders its children", async () => {
    routeDirs({
      "": [dir("results")],
      results: [file("results/base.nc", 2048)],
    })
    mount()

    await userEvent.click(await screen.findByText("results"))

    expect(await screen.findByText("base.nc")).toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(1)
  })

  it("closing a directory unmounts its rows and stops its polling, root keeps polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    routeDirs({
      "": [dir("results")],
      results: [file("results/base.nc", 2048)],
    })
    mount({ live: true })

    await userEvent.click(await screen.findByText("results"))
    await screen.findByText("base.nc")
    await userEvent.click(screen.getByText("results"))
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()

    const rootBefore = dirRequests("").length
    const resultsBefore = dirRequests("results").length
    await vi.advanceTimersByTimeAsync(5000)
    expect(dirRequests("").length).toBeGreaterThan(rootBefore)
    expect(dirRequests("results")).toHaveLength(resultsBefore)
  })

  it("renders a lazily linked file as an ordinary file, with no fill bar", async () => {
    routeDirs({ "": [file("base.nc", 4096), file("config.yaml", 100)] })
    mount()

    const row = await screen.findByTitle("base.nc")
    expect(within(row).getByText("4.0 KB")).toBeInTheDocument()
    expect(screen.queryByRole("progressbar")).toBeNull()
  })

  it("polls a non-live listing never", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    routeDirs({ "": [file("base.nc", 4096)] })
    mount()
    await screen.findByText("base.nc")

    const settled = dirRequests("").length
    await vi.advanceTimersByTimeAsync(15000)
    expect(dirRequests("")).toHaveLength(settled)
  })

  it("starts collapsed again on remount, expansion does not survive unmount", async () => {
    routeDirs({
      "": [dir("results")],
      results: [file("results/base.nc", 2048)],
    })
    const first = mount()
    await userEvent.click(await screen.findByText("results"))
    await screen.findByText("base.nc")
    first.unmount()

    mount()

    await screen.findByText("results")
    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
  })

  it("keeps expansion independent across two mounted trees", async () => {
    routeDirs({
      "": [dir("results")],
      results: [file("results/base.nc", 2048)],
    })
    renderApp(
      <>
        <div data-testid="tree-a">
          <WorkdirTree projectId={PROJECT_ID} />
        </div>
        <div data-testid="tree-b">
          <WorkdirTree projectId={PROJECT_ID} />
        </div>
      </>,
      { stub: http },
    )

    await screen.findAllByText("results")
    const treeA = screen.getByTestId("tree-a")
    const treeB = screen.getByTestId("tree-b")
    await userEvent.click(within(treeA).getByText("results"))

    expect(await within(treeA).findByText("base.nc")).toBeInTheDocument()
    expect(within(treeB).queryByText("base.nc")).not.toBeInTheDocument()
  })

  it("offers only Download on a file and Download folder on a folder, with no promote action", async () => {
    routeDirs({
      "": [dir("results"), file("base.nc", 2048), file("config.yaml", 100)],
    })
    mount()
    await screen.findByText("base.nc")

    for (const [name, item] of [
      ["base.nc", /^download$/i],
      ["config.yaml", /^download$/i],
      ["results", /^download folder$/i],
    ] as const) {
      await userEvent.click(
        within(screen.getByTitle(name)).getByRole("button", { name: /actions/i }),
      )
      expect(await screen.findAllByRole("menuitem")).toHaveLength(1)
      expect(screen.getByRole("menuitem", { name: item })).toBeInTheDocument()
      expect(screen.queryByRole("menuitem", { name: /promote/i })).not.toBeInTheDocument()
      await userEvent.keyboard("{Escape}")
    }
  })

  it("throws a failed directory to the boundary, whose retry refetches it", async () => {
    routeDirs({
      "": [dir("broken")],
      broken: [file("broken/inner.txt", 1)],
    })
    mount()
    await screen.findByText("broken")

    // The next request is the opened directory's, and it fails.
    http.reply({ detail: "boom" }, 500)
    await userEvent.click(screen.getByText("broken"))

    expect(await screen.findByText("boom")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /^retry$/i }))
    // The boundary remounts the tree, so the directory opens again from collapsed.
    await userEvent.click(await screen.findByText("broken"))
    expect(await screen.findByText("inner.txt")).toBeInTheDocument()
  })

  it("shows an empty state for a project with no files", async () => {
    routeDirs({ "": [] })
    mount()
    expect(await screen.findByText(/no files yet/i)).toBeInTheDocument()
  })

  it("shows an empty label inside an empty directory", async () => {
    routeDirs({ "": [dir("results")] })
    mount()
    await userEvent.click(await screen.findByText("results"))
    expect(await screen.findByText("Empty")).toBeInTheDocument()
  })
})

describe("WorkdirTree downloads", () => {
  it("starts the browser download of a file once the check succeeds", async () => {
    routeDirs({ "": [file("config.yaml", 100)] })
    routeDownload("config.yaml", {}, 200)
    mount()
    await screen.findByText("config.yaml")

    await clickDownload("config.yaml")

    await vi.waitFor(() => expect(anchorClicks).toEqual([`${WORKDIR}/config.yaml`]))
    expect(downloadRequests("config.yaml")).toHaveLength(1)
  })

  it("shows the server's detail under a file whose check fails", async () => {
    const detail =
      "The cluster that holds this file is unreachable; open it again once the cluster is back"
    routeDirs({ "": [file("config.yaml", 100)] })
    routeDownload("config.yaml", { detail }, 503)
    mount()
    await screen.findByText("config.yaml")

    await clickDownload("config.yaml")

    expect(await screen.findByRole("alert")).toHaveTextContent(detail)
    expect(anchorClicks).toEqual([])
  })

  it("shows a gone file's detail and refetches the listing", async () => {
    const detail = "This file is no longer on the cluster; the next run retrieves it again"
    routeDirs({ "": [file("config.yaml", 100)] })
    routeDownload("config.yaml", { detail, code: "blob_gone" }, 404)
    mount()
    await screen.findByText("config.yaml")
    const before = dirRequests("").length

    await clickDownload("config.yaml")

    expect(await screen.findByRole("alert")).toHaveTextContent(detail)
    await vi.waitFor(() => expect(dirRequests("").length).toBeGreaterThan(before))
  })

  it("says a run is in progress during a live run, linking to the run", async () => {
    routeDirs({ "": [dir("results")] })
    routeDownload("results", { detail: "live", state: "live", run_id: "run-7" }, 409)
    mount()
    await screen.findByText("results")

    await clickDownload("results", /download folder/i)

    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("A run is in progress.")
    expect(within(alert).getByRole("link")).toHaveAttribute(
      "href",
      expect.stringContaining("run-7"),
    )
  })

  it("says a missing folder is gone, and refetches the listing", async () => {
    routeDirs({ "": [dir("results")] })
    routeDownload("results", { detail: "missing", state: "missing" }, 404)
    mount()
    await screen.findByText("results")
    const before = dirRequests("").length

    await clickDownload("results", /download folder/i)

    expect(await screen.findByRole("alert")).toHaveTextContent("No longer available.")
    await vi.waitFor(() => expect(dirRequests("").length).toBeGreaterThan(before))
  })

  it("keeps the missing answer once the refetched listing drops the folder", async () => {
    const listing = { "": [dir("results"), file("config.yaml", 100)] }
    routeDirs(listing)
    routeDownload("results", { detail: "missing", state: "missing" }, 404)
    mount()
    await screen.findByText("results")
    listing[""] = [file("config.yaml", 100)]

    await clickDownload("results", /download folder/i)

    await vi.waitFor(() => expect(screen.queryByTitle("results")).toBeNull())
    expect(screen.getByRole("alert")).toHaveTextContent("results is no longer available.")
  })

  it("clears an answer when another folder is downloaded", async () => {
    routeDirs({ "": [dir("results"), dir("other")] })
    routeDownload("results", { detail: "live", state: "live" }, 409)
    routeDownload("other", {}, 200)
    mount()
    await screen.findByText("results")

    await clickDownload("results", /download folder/i)
    await screen.findByRole("alert")
    await clickDownload("other", /download folder/i)

    await vi.waitFor(() => expect(anchorClicks).toEqual([`${WORKDIR}/other`]))
    expect(screen.queryByRole("alert")).toBeNull()
  })
})

describe("WorkdirTree folder downloads", () => {
  it("starts the browser download of a folder the door can serve", async () => {
    routeDirs({ "": [dir("results")] })
    routeDownload("results", {}, 200)
    mount()
    await screen.findByText("results")

    await clickDownload("results", /download folder/i)

    await vi.waitFor(() => expect(anchorClicks).toEqual([`${WORKDIR}/results`]))
  })

  it("opening the folder menu does not expand the folder", async () => {
    routeDirs({ "": [dir("results")], results: [file("results/base.nc", 2048)] })
    mount()
    await screen.findByText("results")

    await userEvent.click(
      within(screen.getByTitle("results")).getByRole("button", { name: /actions/i }),
    )
    await screen.findByRole("menuitem", { name: /download folder/i })

    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(0)
  })

  it("collapsing a folder removes the answer on a row inside it", async () => {
    routeDirs({
      "": [dir("results")],
      results: [dir("results/inner")],
    })
    routeDownload("results/inner", { detail: "live", state: "live" }, 409)
    mount()
    await userEvent.click(await screen.findByText("results"))
    await screen.findByText("inner")

    await clickDownload("results/inner", /download folder/i)
    await screen.findByRole("alert")
    await userEvent.click(screen.getByText("results"))
    await userEvent.click(screen.getByText("results"))
    await screen.findByText("inner")

    expect(screen.queryByRole("alert")).toBeNull()
  })
})
