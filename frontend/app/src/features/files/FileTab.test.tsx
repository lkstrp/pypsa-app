/**
 * The file tab's figure section over the query harness: the facts line, and the content
 * shown in place of a board with nothing on it.
 */
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { useEffect } from "react"
import { describe, expect, it, vi } from "vitest"
import { networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import { projectKeys } from "@/lib/api/queries"
import type { Board } from "@/lib/api/types"
import { PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { TabProvider, useTabField } from "@/workspace"
import { useLayoutStore } from "@/workspace/layout/store"
import { FigureSection } from "./sections"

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

const FILES = "/api/v1/projects/p1/files"

const skip = (skipped: NonNullable<Board["skipped"][number]["skipped"]>) => [
  { slug: "file", title: "File", role: "file", first_look: true, skipped },
]

const board = (path: string, over: Partial<Board> = {}): Board => ({
  scope_kind: "figure",
  scope_id: path,
  name: path,
  version: "v1",
  figures: [],
  hidden: [],
  skipped: skip("NO_READER"),
  missing: [],
  ...over,
})

function setup(
  path: string,
  { listed = true, size = 2048, over = {} as Partial<Board>, boardStatus = 200, run = "" } = {},
) {
  const http = stubFetch()
  routeProject(http, { ...PROJECT, effective_role: "editor" })
  http.route("/api/v1/charts/render", { detail: "no render in this test" }, 422)
  const dir = path.split("/").slice(0, -1).join("/")
  const entry = {
    name: path.slice(path.lastIndexOf("/") + 1),
    path,
    kind: "file" as const,
    size,
    media_type: null,
    digest: null as string | null,
  }
  const list = (digest: string | null = null) =>
    http.route(FILES, {
      path: dir,
      at: "",
      entries: listed ? [{ ...entry, digest }] : [],
      stale: false,
      source: "current",
      run_id: null,
    })
  list()
  if (boardStatus === 200) http.route("/api/v1/projects/p1/boards/figure", board(path, over))
  else http.route("/api/v1/projects/p1/boards/figure", { detail: "no board" }, boardStatus)
  const desc = { kind: "file", path, projectId: "p1" } as const
  // A field write needs the tab to be on the layout.
  useLayoutStore.getState().setActiveProject("p1")
  useLayoutStore.getState().open(desc)
  const mount = () =>
    renderApp(
      <TabProvider groupId="g" desc={desc}>
        <SeedRun run={run} />
        <FigureSection entity={desc} />
      </TabProvider>,
      { stub: http },
    )
  return { http, list, mount }
}

/** The run the tab's address carried. */
function SeedRun({ run }: { run: string }) {
  const [, setRun] = useTabField("run")
  useEffect(() => setRun(run), [run, setRun])
  return null
}

const reads = (http: ReturnType<typeof stubFetch>) =>
  http.requests.filter((r) => r.path.startsWith(`${FILES}/`))

describe("file tab facts", () => {
  it("shows path, size, kind and download above a figure", async () => {
    const { mount } = setup("data/costs.csv", {
      over: {
        skipped: [],
        figures: [
          {
            entry_id: "e1",
            slug: null,
            title: "Bars",
            gist: "",
            origin: "catalogue",
            document: null,
            definition: networkDefinition("statistics.bar", ["results/n.record"]),
          },
        ],
      },
    })
    mount()

    expect(await screen.findByText("Bars")).toBeInTheDocument()
    expect(await screen.findByText("2.0 KB")).toBeInTheDocument()
    expect(screen.getByText("data/costs.csv")).toBeInTheDocument()
    expect(screen.getByText("Table")).toBeInTheDocument()
    expect(screen.getByTitle("data/costs.csv · 2.0 KB · Table")).toHaveTextContent(
      "data/costs.csv·2.0 KB·Table",
    )
    expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
      "href",
      `${FILES}/data/costs.csv?as=download`,
    )
  })

  it.each([404, 409])("keeps the facts when the board answers %i", async (status) => {
    const { mount } = setup("data/costs.csv", { boardStatus: status })
    mount()

    expect(await screen.findByText("The figures could not be loaded")).toBeInTheDocument()
    expect(screen.getByText("2.0 KB")).toBeInTheDocument()
  })

  it("says a file the listing does not hold is not in the project", async () => {
    const { mount } = setup("data/gone.csv", { listed: false, boardStatus: 404 })
    mount()

    expect(await screen.findByText("This file is not in the project.")).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Download" })).not.toBeInTheDocument()
  })

  it.each([
    ["beside the facts", true],
    ["for a file that is gone", false],
  ])("offers the run's differing version %s", async (_, listed) => {
    const { http, mount } = setup("data/costs.csv", { listed, run: "r1" })
    http.route("/api/v1/runs/r1", () => ({ id: "r1", project_id: "p1", status: "COMPLETED" }))
    http.route("/api/v1/runs/r1/jobs", () => ({ jobs: [], rules: [], rulegraph: null }))
    http.route("/api/v1/projects/p1/run-file", () => ({ kept: true, differs: true }))
    http.route(`${FILES}/data/costs.csv`, "a\n1\n", 200)
    mount()

    expect(
      await screen.findByRole("link", { name: "Download the run's version" }),
    ).toBeInTheDocument()
  })

  it("still offers the download when the listing fails", async () => {
    const { http, mount } = setup("plots/a.html")
    http.route(FILES, { detail: "boom" }, 500)
    mount()

    expect(await screen.findByText("The app has no chart for this kind of file.")).toBeVisible()
    expect(await screen.findByText("The file's details could not be loaded.")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
      "href",
      `${FILES}/plots/a.html?as=download`,
    )
  })

  it("says so too when the directory itself is gone", async () => {
    const { http, mount } = setup("gone/a.csv", { boardStatus: 404 })
    http.route(FILES, { detail: "no such directory" }, 404)
    mount()

    expect(await screen.findByText("This file is not in the project.")).toBeInTheDocument()
  })
})

describe("file tab content", () => {
  it("shows an image inline", async () => {
    const { http, mount } = setup("plots/a.png")
    mount()

    // The facts first: the listing gives the image its revision.
    await screen.findByText("2.0 KB")
    const img = await screen.findByRole("img", { name: "a.png" })
    expect(img.getAttribute("src")).toMatch(`${FILES}/plots/a.png?as=inline&rev=`)
    expect(reads(http)).toHaveLength(0)

    fireEvent.error(img)
    expect(screen.getByRole("alert")).toHaveTextContent("The image could not be loaded.")
    expect(screen.getByRole("link", { name: "Download" })).toBeInTheDocument()
  })

  const src = () => screen.getByRole("img").getAttribute("src")
  const refetch = async (client: ReturnType<ReturnType<typeof setup>["mount"]>["client"]) => {
    // Past the millisecond the last listing is stamped with.
    await new Promise((resolve) => setTimeout(resolve, 2))
    await act(() => client.invalidateQueries({ queryKey: projectKeys.workdirRoot("p1") }))
  }

  it("reloads an image rewritten at the same size, and only then", async () => {
    const { list, mount } = setup("plots/a.svg")
    list("aaa")
    const { client } = mount()
    await screen.findByText("2.0 KB")
    fireEvent.error(await screen.findByRole("img"))

    await refetch(client)
    expect(screen.getByRole("alert")).toHaveTextContent("The image could not be loaded.")

    list("bbb")
    await refetch(client)
    await waitFor(() => expect(src()).toBe(`${FILES}/plots/a.svg?as=inline&rev=bbb`))
  })

  it("reloads an image on every listing that knows no digest", async () => {
    const { mount } = setup("plots/a.svg")
    const { client } = mount()
    await screen.findByText("2.0 KB")
    await screen.findByRole("img")
    const before = src()

    await refetch(client)
    await waitFor(() => expect(src()).not.toBe(before))
  })

  it("shows a whole text file as text", async () => {
    const { http, mount } = setup("config/a.yaml")
    http.route(`${FILES}/config/a.yaml`, "run: <b>x</b>\nsolve: true\n", 200)
    mount()

    expect(await screen.findByText(/run: <b>x<\/b>/)).toHaveTextContent("solve: true")
    expect(screen.queryByText(/Showing the first/)).not.toBeInTheDocument()
  })

  it("says above a long text file that it is cut off", async () => {
    const { http, mount } = setup("logs/a.log", { size: 3 * 1024 * 1024 })
    http.route(`${FILES}/logs/a.log`, `head\n${"x".repeat(100 * 1024)}`, 200)
    mount()

    expect(await screen.findByText("head")).toBeInTheDocument()
    const note = screen.getByText("Showing the first 100 KB of 3.0 MB.")
    expect(note.compareDocumentPosition(screen.getByText("head"))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
    expect(screen.queryByText(/xxx/)).not.toBeInTheDocument()
    expect(screen.getAllByRole("link", { name: "Download" })).toHaveLength(1)
  })

  it("shows a CSV that does not chart as text", async () => {
    const { http, mount } = setup("data/names.csv", {
      over: { skipped: skip("NOTHING_TO_DRAW") },
    })
    http.route(`${FILES}/data/names.csv`, "name\nalpha\n", 200)
    mount()

    expect(await screen.findByText(/alpha/)).toBeInTheDocument()
  })

  it("shows HTML as its reason and the download, never its content", async () => {
    const { http, mount } = setup("plots/a.html")
    mount()

    expect(await screen.findByText("The app has no chart for this kind of file.")).toBeVisible()
    expect(screen.getAllByRole("link", { name: "Download" })).toHaveLength(1)
    expect(reads(http)).toHaveLength(0)
  })

  it("keeps the facts and the download when the text read fails", async () => {
    const { http, mount } = setup("config/a.yaml")
    http.route(`${FILES}/config/a.yaml`, { detail: "nope" }, 500)
    mount()

    expect(await screen.findByRole("alert")).toHaveTextContent("The file could not be read.")
    expect(screen.getByText("2.0 KB")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Download" })).toBeInTheDocument()
  })

  it("still offers to restore a hidden default figure", async () => {
    const { http, mount } = setup("config/a.yaml", {
      over: { skipped: [], hidden: [{ slug: "file-bars", title: "Bars" }] },
    })
    mount()

    expect(await screen.findByText("1 more figure")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Show" })).toBeInTheDocument()
    expect(reads(http)).toHaveLength(0)
  })
})
