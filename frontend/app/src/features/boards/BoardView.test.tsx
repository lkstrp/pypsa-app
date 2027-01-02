/**
 * `BoardView` over the query harness: figures in board order with their origin lines, the empty
 * state, role gating of Remove and Show, the two mutations on the wire, and the one-shot focus.
 */
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { refKey } from "@/workspace/layout/model"
import { fixture, networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import { versionInfo } from "@/test/fixtures/documents"
import { stubIntersection, stylePanes } from "@/test/intersection"
import type { Board, BoardFigure } from "@/lib/api/types"
import {
  PROJECT,
  apiRequests,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { activeSlice, refOf, reveal, TabProvider, useLayoutStore } from "@/workspace"
import { BoardView } from "./index"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))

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

const NET = "results/networks/base.record"
const NET_TAB = { kind: "network", path: NET, projectId: "p1" } as const
const BOARD_PATH = "/api/v1/projects/p1/boards/results"

const figure = (over: Partial<BoardFigure>): BoardFigure => ({
  entry_id: "e1",
  slug: null,
  title: "Capacity",
  gist: "What is built",
  origin: "catalogue",
  document: null,
  definition: networkDefinition("statistics.bar", [NET]),
  ...over,
})

const board = (over: Partial<Board> = {}): Board => ({
  scope_kind: "results",
  scope_id: NET,
  name: "base",
  version: "v1",
  figures: [],
  hidden: [],
  skipped: [],
  missing: [],
  ...over,
})

let http: FetchStub
const scrollIntoView = vi.fn()

function setup(role: "editor" | "viewer" = "editor") {
  http = stubFetch()
  routeProject(http, { ...PROJECT, effective_role: role })
  // The charts render route is not under test: a failing render shows inside the figure.
  http.route("/api/v1/charts/render", { detail: "no render in this test" }, 422)
  return http
}

const mount = () =>
  renderApp(
    <TabProvider groupId="g" desc={NET_TAB}>
      <BoardView projectId="p1" kind="results" scopeId={NET} />
    </TabProvider>,
    { stub: http },
  )
/** Show the item the way a chat card does: open the tab at the section and ask for a focus. */
const ask = (item: string, section = "results") =>
  act(() => {
    reveal({ surface: `network:${NET}`, section, item }, "p1")
  })
const storedItem = () =>
  activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(NET_TAB))]?.fields.item

beforeEach(() => {
  mobile.value = false
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useLayoutStore.getState().setActiveProject("p1")
  scrollIntoView.mockClear()
  Element.prototype.scrollIntoView = scrollIntoView
})

describe("BoardView", () => {
  it("renders figures in board order with their origin lines", async () => {
    setup()
    http.route(BOARD_PATH, {
      ...board({
        figures: [
          figure({ entry_id: "a", title: "First", origin: "catalogue" }),
          figure({ entry_id: "b", title: "Second", origin: "asked", gist: null }),
          figure({ entry_id: "c", title: "Third", origin: "adjusted" }),
        ],
      }),
    })
    mount()
    await screen.findByRole("heading", { name: "First" })
    const sections = document.querySelectorAll("section[id^='board-']")
    expect([...sections].map((s) => s.id)).toEqual(["board-a", "board-b", "board-c"])
    // A default figure carries no origin line; one from chat says so.
    expect(sections[0]!.querySelectorAll("header p")).toHaveLength(1)
    expect(screen.getByText("Asked for in chat")).toBeInTheDocument()
    expect(screen.getByText("Adjusted in chat")).toBeInTheDocument()
  })

  it("hands the extra action a figure's chart, or its slot while it has none", async () => {
    setup()
    http.route("/api/v1/charts/render", fixture("statistics.bar"))
    const document = {
      id: "d1",
      kind: "chart" as const,
      address: "chart:d1",
      name: "Own",
      listed: true,
      slug: null,
      project_id: "p1",
      effective_role: "owner" as const,
      created_at: "2026-08-04T10:00:00Z",
      updated_at: "2026-08-04T10:00:00Z",
      version: versionInfo(1),
    }
    http.route(
      BOARD_PATH,
      board({ figures: [figure({ entry_id: "a", document }), figure({ entry_id: "b" })] }),
    )
    renderApp(
      <TabProvider groupId="g" desc={NET_TAB}>
        <BoardView
          projectId="p1"
          kind="results"
          scopeId={NET}
          renderExtra={(address) => <span>cites {address}</span>}
        />
      </TabProvider>,
      { stub: http },
    )

    expect(await screen.findByText("cites chart:d1")).toBeInTheDocument()
    expect(await screen.findByText(`cites network:${NET}#results/b`)).toBeInTheDocument()
  })

  it("scrolls inside its pane, with figures and without", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "a", title: "First" })] }))
    const { unmount } = mount()
    const heading = await screen.findByRole("heading", { name: "First" })
    expect(heading.closest(".flex-1.overflow-y-auto")).not.toBeNull()
    unmount()

    http.route(BOARD_PATH, board())
    mount()
    const empty = await screen.findByText("No figures yet")
    expect(empty.closest(".h-full.overflow-y-auto")).not.toBeNull()
  })

  it("lists the unsolved reason first in the empty state and links to the map", async () => {
    setup()
    const entry = { role: "r", title: "t", definition: null, first_look: false }
    http.route(
      BOARD_PATH,
      board({
        skipped: [
          { ...entry, slug: "a", skipped: "NO_LOAD" },
          { ...entry, slug: "b", skipped: "UNSOLVED" },
        ],
      }),
    )
    mount()
    const items = await screen.findAllByRole("listitem")
    expect(items[0]).toHaveTextContent(/not solved/i)
    expect(items[1]).toHaveTextContent(/load/i)
    const link = screen.getByRole("link", { name: /map/i })
    expect(link.getAttribute("href")).toContain("section=map")
  })

  it("shows a retry button on error that refetches", async () => {
    setup()
    http.route(BOARD_PATH, { detail: "boom" }, 500)
    mount()
    const retry = await screen.findByRole("button", { name: /retry/i })
    http.route(BOARD_PATH, board({ figures: [figure({ title: "Back" })] }))
    await userEvent.click(retry)
    expect(await screen.findByRole("heading", { name: "Back" })).toBeInTheDocument()
  })

  it("says a comparison's networks are being converted instead of failing", async () => {
    setup()
    http.route(
      BOARD_PATH,
      { code: "network_converting", state: "converting", path: NET, detail: "Being prepared." },
      409,
    )
    mount()
    expect(await screen.findByText("Converting…")).toBeVisible()
    expect(screen.queryByText(/could not be loaded/)).toBeNull()
  })

  it("keeps saying so while it asks again", async () => {
    setup()
    http.route(
      BOARD_PATH,
      { code: "network_converting", state: "converting", path: NET, detail: "Being prepared." },
      409,
    )
    const { client } = mount()
    await screen.findByText("Converting…")

    http.route(BOARD_PATH, () => new Promise(() => {}))
    void client.invalidateQueries({ queryKey: ["boards"] })
    await waitFor(() => expect(client.isFetching({ queryKey: ["boards"] })).toBe(1))
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.getByText("Converting…")).toBeVisible()
  })

  it("takes an open board down once its networks convert", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({})] }))
    const { client } = mount()
    await screen.findByRole("heading", { name: "Capacity" })

    http.route(
      BOARD_PATH,
      { code: "network_converting", state: "converting", path: NET, detail: "Being prepared." },
      409,
    )
    void client.invalidateQueries({ queryKey: ["boards"] })
    expect(await screen.findByText("Converting…")).toBeVisible()
    expect(screen.queryByRole("heading", { name: "Capacity" })).toBeNull()
  })

  it("gives a viewer no Remove and no Show", async () => {
    setup("viewer")
    http.route(
      BOARD_PATH,
      board({ figures: [figure({})], hidden: [{ slug: "gone", title: "Gone" }] }),
    )
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    expect(screen.getByText(/1 more figure/i)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^(delete|remove)/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^show$/i })).not.toBeInTheDocument()
  })

  it("shows Adjust to an editor and not to a viewer", async () => {
    for (const role of ["editor", "viewer"] as const) {
      setup(role)
      http.route(BOARD_PATH, board({ figures: [figure({})] }))
      const view = renderApp(
        <BoardView
          projectId="p1"
          kind="results"
          scopeId={NET}
          renderAdjust={() => <button>Adjust</button>}
        />,
        { stub: http },
      )
      await screen.findByRole("heading", { name: "Capacity" })
      expect(screen.queryByRole("button", { name: "Adjust" }) !== null).toBe(role === "editor")
      view.unmount()
    }
  })

  it.each([
    ["results", NET, `network:${NET}#results/e1`],
    ["inputs", "results/networks", "inputs:results/networks#inputs/e1"],
    ["compare", "r1", "run:r1#compare/e1"],
  ] as const)("hands Adjust the address of a %s figure's place", async (kind, scopeId, place) => {
    setup()
    http.route(
      `/api/v1/projects/p1/boards/${kind}`,
      board({ scope_kind: kind, scope_id: scopeId, figures: [figure({})] }),
      200,
    )
    const renderAdjust = vi.fn(() => null)
    renderApp(
      <BoardView projectId="p1" kind={kind} scopeId={scopeId} renderAdjust={renderAdjust} />,
      { stub: http },
    )
    await waitFor(() =>
      expect(renderAdjust).toHaveBeenLastCalledWith({
        address: place,
        place,
        title: "Capacity",
      }),
    )
  })

  it("shows each missing figure after the figures and removes its row on Remove figure", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({})], missing: ["row-9"] }))
    http.route(`${BOARD_PATH}/entries/row-9`, board({ figures: [figure({})] }))
    mount()
    const placeholder = await screen.findByText("Missing figure")
    const heading = screen.getByRole("heading", { name: "Capacity" })
    expect(heading.compareDocumentPosition(placeholder)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(screen.getByText("The chart shown here was deleted.")).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Remove figure" }))

    await waitFor(() => expect(screen.queryByText("Missing figure")).not.toBeInTheDocument())
    expect(apiRequests(http).find((r) => r.method === "DELETE")?.path).toBe(
      `${BOARD_PATH}/entries/row-9`,
    )
  })

  it("shows the missing figures of a board with no other figure, to a viewer without Remove figure", async () => {
    setup("viewer")
    http.route(BOARD_PATH, board({ missing: ["row-1", "row-2"] }))
    mount()
    expect(await screen.findAllByText("Missing figure")).toHaveLength(2)
    expect(screen.queryByText("No figures yet")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Remove figure" })).not.toBeInTheDocument()
  })

  it("issues DELETE on Remove and POST on Restore", async () => {
    setup()
    http.route(
      BOARD_PATH,
      board({ figures: [figure({ entry_id: "e1" })], hidden: [{ slug: "gone", title: "Gone" }] }),
    )
    http.route(`${BOARD_PATH}/entries/e1`, board({ figures: [] }))
    http.route(`${BOARD_PATH}/restore`, board({ figures: [figure({ title: "Restored" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })

    await userEvent.click(screen.getByRole("button", { name: /^show$/i }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Gone" }))
    expect(await screen.findByRole("heading", { name: "Restored" })).toBeInTheDocument()
    const restore = apiRequests(http).find((r) => r.path.endsWith("/restore"))
    expect(restore?.method).toBe("POST")
    expect(restore?.url).toContain("slug=gone")

    await userEvent.click(await screen.findByRole("button", { name: /^(delete|remove)/i }))
    await waitFor(() => expect(apiRequests(http).some((r) => r.method === "DELETE")).toBe(true))
  })

  it("scrolls to a focused entry and rings it", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    ask("e1")
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    const el = document.getElementById("board-e1")!
    expect(el).toHaveAttribute("data-ringed")
  })

  it("scrolls to its own figure when another board shows the same entry", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    const other = { ...NET_TAB, path: "results/networks/other.record" }
    renderApp(
      <>
        <TabProvider groupId="a" desc={other}>
          <BoardView projectId="p1" kind="results" scopeId={other.path} />
        </TabProvider>
        <TabProvider groupId="b" desc={NET_TAB}>
          <BoardView projectId="p1" kind="results" scopeId={NET} />
        </TabProvider>
      </>,
      { stub: http },
    )
    await waitFor(() => expect(document.querySelectorAll("#board-e1")).toHaveLength(2))
    ask("e1")
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    expect(scrollIntoView.mock.contexts[0]).toBe(document.querySelectorAll("#board-e1")[1])
  })

  it("realigns the focused entry when the page grows under the smooth scroll", async () => {
    const callbacks: ((entries: unknown[]) => void)[] = []
    const disconnected = vi.fn()
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: (entries: unknown[]) => void) {
          callbacks.push(cb)
        }
        observe() {}
        disconnect() {
          disconnected()
        }
      },
    )
    try {
      setup()
      http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
      mount()
      await screen.findByRole("heading", { name: "Capacity" })
      ask("e1")
      await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
      act(() => callbacks.forEach((cb) => cb([])))
      expect(scrollIntoView).toHaveBeenCalledTimes(1)
      act(() => callbacks.forEach((cb) => cb([])))
      expect(scrollIntoView).toHaveBeenCalledTimes(2)
      expect(scrollIntoView).toHaveBeenLastCalledWith({ behavior: "auto", block: "start" })
      // A press on the scrollbar hands the scroll back to the user.
      disconnected.mockClear()
      fireEvent.pointerDown(document.querySelector(".flex-1.overflow-y-auto")!)
      expect(disconnected).toHaveBeenCalled()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it("ignores a focus request for another section", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    ask("e1", "map")
    await new Promise((r) => setTimeout(r, 50))
    expect(scrollIntoView).not.toHaveBeenCalled()
    expect(document.getElementById("board-e1")).not.toHaveAttribute("data-ringed")
  })

  it("refetches once when the focused entry is missing, then focuses it", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    http.route(
      BOARD_PATH,
      board({
        figures: [figure({ entry_id: "e1" }), figure({ entry_id: "e2", title: "New one" })],
      }),
    )
    const before = apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    ask("e2")
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1)
    expect(document.getElementById("board-e2")).not.toBeNull()
  })

  it("refetches only once for an entry that never appears", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    const before = apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    ask("ghost")
    await waitFor(() =>
      expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1),
    )
    await new Promise((r) => setTimeout(r, 50))
    expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBe(before + 1)
    expect(scrollIntoView).not.toHaveBeenCalled()
    await waitFor(() => expect(storedItem()).toBeUndefined())
  })

  it("keeps the item when the refetch fails, then focuses it on a later read", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    const { client } = mount()
    await screen.findByRole("heading", { name: "Capacity" })
    http.route(BOARD_PATH, { detail: "boom" }, 500)
    const before = apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    ask("e2")
    await waitFor(() =>
      expect(apiRequests(http).filter((r) => r.path === BOARD_PATH).length).toBeGreaterThan(before),
    )
    await waitFor(() => expect(client.isFetching()).toBe(0))
    await new Promise((r) => setTimeout(r, 50))
    expect(storedItem()).toBe("e2")
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e2", title: "New one" })] }))
    act(() => void client.refetchQueries())
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
  })

  it("clears two missing entries asked within one refetch, then still serves a new figure", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    const count = () => apiRequests(http).filter((r) => r.path === BOARD_PATH).length
    const before = count()
    ask("ghost1")
    ask("ghost2")
    await waitFor(() => expect(count()).toBeGreaterThan(before))
    await waitFor(() => expect(storedItem()).toBeUndefined())
    await new Promise((r) => setTimeout(r, 50))
    expect(scrollIntoView).not.toHaveBeenCalled()
    http.route(
      BOARD_PATH,
      board({
        figures: [figure({ entry_id: "e1" }), figure({ entry_id: "e2", title: "New one" })],
      }),
    )
    const mid = count()
    ask("e2")
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    expect(count()).toBeGreaterThan(mid)
    expect(document.getElementById("board-e2")).not.toBeNull()
  })

  it("lets a superseded refetch not answer for an item asked again", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    let open!: () => void
    const gate = new Promise<void>((resolve) => (open = resolve))
    http.route(BOARD_PATH, async () => {
      await gate
      return board({
        figures: [figure({ entry_id: "e1" }), figure({ entry_id: "e2", title: "New one" })],
      })
    })
    ask("e2")
    ask("ghost")
    ask("e2")
    await new Promise((r) => setTimeout(r, 50))
    open()
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    expect(document.getElementById("board-e2")).toHaveAttribute("data-ringed")
  })

  it("sets the item when a figure opens full screen", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    useLayoutStore.getState().open(NET_TAB)
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    await userEvent.click(screen.getByRole("button", { name: "Fullscreen" }))
    expect(storedItem()).toBe("e1")
  })

  it("clears the item when its figure is removed", async () => {
    setup()
    http.route(BOARD_PATH, board({ figures: [figure({ entry_id: "e1" })] }))
    http.route(`${BOARD_PATH}/entries/e1`, board({ figures: [] }))
    useLayoutStore.getState().open(NET_TAB, { fields: { item: "e1" } })
    mount()
    await screen.findByRole("heading", { name: "Capacity" })
    await userEvent.click(await screen.findByRole("button", { name: /^(delete|remove)/i }))
    await waitFor(() => expect(storedItem()).toBeUndefined())
  })
})

describe("BoardView on a compare board", () => {
  it("says the run needs two members and lists the reasons", async () => {
    setup()
    http.route(
      "/api/v1/projects/p1/boards/compare",
      board({
        scope_kind: "compare",
        scope_id: "r1",
        skipped: [
          {
            role: "r",
            title: "t",
            definition: null,
            first_look: false,
            slug: "few-members",
            skipped: "FEW_MEMBERS",
          },
          {
            role: "r",
            title: "t",
            definition: null,
            first_look: false,
            slug: "stochastic",
            skipped: "STOCHASTIC",
          },
        ],
      }),
    )
    renderApp(<BoardView projectId="p1" kind="compare" scopeId="r1" />, { stub: http })
    expect(await screen.findByText("Needs two solved scenarios or horizons.")).toBeInTheDocument()
    expect(
      screen.getByText("The run has fewer than two solved scenarios or horizons."),
    ).toBeInTheDocument()
    expect(screen.getByText("A member is a stochastic network.")).toBeInTheDocument()
  })
})

describe("BoardView on a compare board without the few-members reason", () => {
  it("shows the reason, not the needs-two sentence", async () => {
    setup()
    http.route(
      "/api/v1/projects/p1/boards/compare",
      board({
        scope_kind: "compare",
        scope_id: "r1",
        skipped: [
          {
            role: "r",
            title: "t",
            definition: null,
            first_look: false,
            slug: "too-many-members",
            skipped: "TOO_MANY_MEMBERS",
          },
        ],
      }),
    )
    renderApp(<BoardView projectId="p1" kind="compare" scopeId="r1" />, { stub: http })
    expect(await screen.findByText("The run has more than twelve networks.")).toBeInTheDocument()
    expect(screen.queryByText("Needs two solved scenarios or horizons.")).not.toBeInTheDocument()
  })
})

describe("BoardView on an inputs board", () => {
  const INPUTS_BOARD_PATH = "/api/v1/projects/p1/boards/inputs"
  const FOLDER = "test"
  const inputsBoard = (over: Partial<Board> = {}): Board =>
    board({ scope_kind: "inputs", scope_id: FOLDER, name: FOLDER, version: "r1", ...over })
  const mountInputs = () =>
    renderApp(<BoardView projectId="p1" kind="inputs" scopeId={FOLDER} />, { stub: http })

  it("reads the version from the response and never lists networks", async () => {
    setup()
    http.route(INPUTS_BOARD_PATH, inputsBoard({ figures: [figure({ title: "Lines" })] }))
    mountInputs()
    await screen.findByRole("heading", { name: "Lines" })
    expect(apiRequests(http).some((r) => r.path.endsWith("/networks"))).toBe(false)
  })

  it("keeps the not-found state while a poll is in flight", async () => {
    setup()
    http.route(INPUTS_BOARD_PATH, { detail: "not found" }, 404)
    const { client } = renderApp(
      <BoardView projectId="p1" kind="inputs" scopeId={FOLDER} notFound={<p>No files yet</p>} />,
      { stub: http },
    )
    await screen.findByText("No files yet")
    let open!: () => void
    const gate = new Promise<void>((resolve) => (open = resolve))
    http.route(INPUTS_BOARD_PATH, async () => {
      await gate
      return inputsBoard({ figures: [figure({ title: "Lines" })] })
    })
    act(() => void client.refetchQueries())
    await waitFor(() => expect(client.isFetching()).toBeGreaterThan(0))
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.getByText("No files yet")).toBeInTheDocument()
    open()
    expect(await screen.findByRole("heading", { name: "Lines" })).toBeInTheDocument()
  })

  it("shows progress for a figure whose file a run holds live", async () => {
    setup()
    http.route(
      INPUTS_BOARD_PATH,
      inputsBoard({
        figures: [figure({ title: "Lines", definition: fixture("geometry.lines").definition })],
      }),
    )
    http.route(
      "/api/v1/charts/render",
      {
        detail: "live",
        state: "live",
        path: "inputs/lines.geojson",
      },
      409,
    )
    mountInputs()
    expect(await screen.findByRole("status")).toHaveTextContent(
      "A run is live; inputs/lines.geojson is not settled",
    )
    expect(screen.queryByRole("progressbar")).toBeNull()
  })
})

describe("BoardView viewport gate", () => {
  it("renders a figure's chart only once it nears the board's pane, or for printing", async () => {
    const io = stubIntersection()
    const unstyle = stylePanes()
    try {
      setup()
      const renders = () => apiRequests(http).filter((r) => r.path === "/api/v1/charts/render")
      const of = (entry_id: string) =>
        figure({
          entry_id,
          title: `Figure ${entry_id}`,
          definition: networkDefinition("statistics.bar", [`${entry_id}.record`]),
        })
      http.route(
        BOARD_PATH,
        board({
          figures: [of("a"), of("b"), of("c")],
        }),
      )
      mount()
      await screen.findByRole("heading", { name: "Figure c" })
      expect(renders()).toHaveLength(0)
      const pane = document.querySelector(".flex-1.overflow-y-auto")
      expect([...io.observers].map((o) => o.options.root)).toEqual([pane, pane, pane])

      const first = document.getElementById("board-a")!
      io.enter(first)
      await waitFor(() => expect(renders()).toHaveLength(1))
      io.leave()
      expect(first.querySelector("[data-slot='skeleton']")).toBeNull()

      act(() => void window.dispatchEvent(new Event("beforeprint")))
      await waitFor(() => expect(renders()).toHaveLength(3))
      expect(io.observers.size).toBe(0)
    } finally {
      unstyle()
      vi.unstubAllGlobals()
    }
  })
})
