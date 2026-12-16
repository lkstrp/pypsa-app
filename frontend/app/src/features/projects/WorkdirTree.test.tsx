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
const FILES = `/api/v1/projects/${PROJECT_ID}/files`

let http: FetchStub

const nameOf = (path: string) => path.split("/").at(-1) ?? path

const file = (path: string, size: number, extra: Partial<WorkdirEntry> = {}): WorkdirEntry => ({
  name: nameOf(path),
  path,
  kind: "file",
  size,
  media_type: null,
  digest: null,
  ...extra,
})

const dir = (path: string, extra: Partial<WorkdirEntry> = {}): WorkdirEntry => ({
  name: nameOf(path),
  path,
  kind: "dir",
  size: null,
  media_type: null,
  digest: null,
  ...extra,
})

/** Stub the workdir route per directory. The harness matches on pathname only. */
const routeDirs = (byPath: Record<string, WorkdirEntry[]>) =>
  http.route(FILES, (request: RecordedRequest) => {
    const path = new URL(request.url).searchParams.get("path") ?? ""
    return {
      path,
      at: "",
      entries: byPath[path] ?? [],
      stale: false,
      source: "current",
      run_id: null,
    }
  })

const dirRequests = (path: string) =>
  apiRequests(http).filter(
    (r) => r.path === FILES && (new URL(r.url).searchParams.get("path") ?? "") === path,
  )

/** Open the row's actions menu. */
const openMenu = (name: string) =>
  userEvent.click(within(screen.getByTitle(name)).getByRole("button", { name: /actions/i }))

const mount = (props: { live?: boolean } = {}) => {
  return renderApp(<WorkdirTree projectId={PROJECT_ID} {...props} />, {
    stub: http,
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  http = stubFetch()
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
        within(screen.getByTitle(name)).getByRole("button", {
          name: /actions/i,
        }),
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
  it("links a file's Download item to the download route", async () => {
    routeDirs({ "": [file("config.yaml", 100)] })
    mount()
    await screen.findByText("config.yaml")

    await openMenu("config.yaml")

    expect(await screen.findByRole("menuitem", { name: /^download$/i })).toHaveAttribute(
      "href",
      `${FILES}/config.yaml?as=download`,
    )
  })
})

describe("WorkdirTree folder downloads", () => {
  it("links a folder's Download folder item to the zip route", async () => {
    routeDirs({ "": [dir("results")] })
    mount()
    await screen.findByText("results")

    await openMenu("results")

    expect(await screen.findByRole("menuitem", { name: /download folder/i })).toHaveAttribute(
      "href",
      `${FILES}/results?as=zip`,
    )
  })

  it("opening the folder menu does not expand the folder", async () => {
    routeDirs({
      "": [dir("results")],
      results: [file("results/base.nc", 2048)],
    })
    mount()
    await screen.findByText("results")

    await userEvent.click(
      within(screen.getByTitle("results")).getByRole("button", {
        name: /actions/i,
      }),
    )
    await screen.findByRole("menuitem", { name: /download folder/i })

    expect(screen.queryByText("base.nc")).not.toBeInTheDocument()
    expect(dirRequests("results")).toHaveLength(0)
  })
})
