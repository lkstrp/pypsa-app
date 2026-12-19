import { act, fireEvent, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useShellStore } from "@/shell/store"
import { activeSlice, useLayoutStore } from "@/workspace/layout/store"
import { beginPicking } from "@/workspace/stage/picking"
import { useRenameStore } from "@/workspace/rename"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import type { Layout, Pane, SurfaceRef, Tab } from "@/workspace/layout/model"
import type { StripMetrics } from "@/workspace/stage/use-strip-metrics"
import { Stage } from "@/workspace/stage/Stage"
import { layoutCallbacks, resetController } from "@/workspace/assistant-layout/controller"

vi.mock("@/features/reports/ReportTab", () => ({
  default: () => <p>report pane</p>,
}))
vi.mock("@/features/map/MapTab", () => ({ default: () => <p>map pane</p> }))

const metrics = vi.hoisted(() => ({ value: null as StripMetrics | null }))
vi.mock("@/workspace/stage/use-strip-metrics", () => ({
  useStripMetrics: () => metrics.value,
}))

// Capture the splitter's callbacks so a drag end can be simulated; jsdom has no layout to drag.
const groups = vi.hoisted(() => ({
  props: [] as {
    onLayoutChanged?: (l: Record<string, number>, m?: unknown) => void
  }[],
}))
vi.mock("@/components/ui/resizable", async (original) => {
  const actual = await original<typeof import("@/components/ui/resizable")>()
  return {
    ...actual,
    ResizablePanelGroup: (props: Parameters<typeof actual.ResizablePanelGroup>[0]) => {
      groups.props.push(props as never)
      return <actual.ResizablePanelGroup {...props} />
    },
  }
})

// Capture the one drop monitor so a library entry drop can be simulated; jsdom has no pointer drag.
const monitors = vi.hoisted(() => ({
  configs: [] as {
    canMonitor?: (a: never) => boolean
    onDrop?: (a: never) => void
  }[],
  targets: [] as { element: Element; canDrop?: (a: never) => boolean }[],
}))
vi.mock("@atlaskit/pragmatic-drag-and-drop/element/adapter", async (original) => {
  const actual =
    await original<typeof import("@atlaskit/pragmatic-drag-and-drop/element/adapter")>()
  return {
    ...actual,
    monitorForElements: (config: (typeof monitors.configs)[number]) => {
      monitors.configs.push(config)
      return actual.monitorForElements(config as never)
    },
    dropTargetForElements: (config: (typeof monitors.targets)[number]) => {
      monitors.targets.push(config)
      return actual.dropTargetForElements(config as never)
    },
  }
})

const report = (id: string): SurfaceRef => ({ kind: "report", id })
const tab = (ref: SurfaceRef, flags: Partial<Tab> = {}): Tab => ({
  ref,
  pinned: false,
  byAssistant: false,
  ...flags,
})
const pane = (id: string, tabs: Tab[], active = 0): Pane => ({
  type: "pane",
  id,
  tabs,
  active,
})

function stage(layout: Layout) {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("A")
  expect(useLayoutStore.getState().applyLink(layout)).toBe(true)
}
const two = (left: Pane, right: Pane): Layout => ({
  root: {
    type: "split",
    id: "s1",
    dir: "h",
    children: [
      { node: left, size: 60 },
      { node: right, size: 40 },
    ],
  },
})
const present = () => activeSlice(useLayoutStore.getState())!.history.present

let http: FetchStub
const renderStage = () => renderApp(<Stage empty={null} />, { stub: http })

beforeEach(() => {
  http = stubFetch()
  for (const id of ["r1", "r2", "r3", "r4", "r5", "r6"])
    http.route(`/api/v1/reports/${id}`, () => ({
      id,
      name: `Report ${id}`,
      project_id: "A",
    }))
  http.route("/api/v1/maps/m1", () => ({
    id: "m1",
    name: "Plan",
    project_id: "A",
    spec: { version: 1, layers: [] },
  }))
  metrics.value = null
  groups.props.length = 0
  useShellStore.setState(useShellStore.getInitialState())
})

describe("pills", () => {
  it("renders one per tab, marks the active one, shows the pin glyph and the assistant dot", async () => {
    stage({
      root: pane(
        "p1",
        [tab(report("r1"), { pinned: true }), tab(report("r2"), { byAssistant: true })],
        1,
      ),
    })
    renderStage()
    const tabs = await screen.findAllByRole("tab")
    expect(tabs).toHaveLength(2)
    expect(tabs[1]).toHaveAttribute("aria-selected", "true")
    expect(within(tabs[0]).getByLabelText("Pinned")).toBeTruthy()
    expect(within(tabs[1]).getByLabelText("Placed by the assistant")).toBeTruthy()
    expect(await within(tabs[0]).findByText("Report r1")).toBeTruthy()
  })

  it("mounts only the active surface", async () => {
    stage({
      root: pane("p1", [tab(report("r1")), tab({ kind: "map", id: "m1" })], 0),
    })
    renderStage()
    expect(await screen.findByText("report pane")).toBeTruthy()
    expect(screen.queryByText("map pane")).toBeNull()
  })

  it("the context menu pins, closes and closes others", async () => {
    stage({
      root: pane("p1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))]),
    })
    renderStage()
    const user = userEvent.setup()
    const pill = (await screen.findAllByRole("tab"))[1]
    fireEvent.contextMenu(pill)
    await user.click(await screen.findByRole("menuitem", { name: "Pin" }))
    expect(present().root).toMatchObject({ tabs: [{}, { pinned: true }, {}] })

    fireEvent.contextMenu(screen.getAllByRole("tab")[1])
    await user.click(await screen.findByRole("menuitem", { name: "Unpin" }))
    expect(present().root).toMatchObject({ tabs: [{}, { pinned: false }, {}] })

    fireEvent.contextMenu(screen.getAllByRole("tab")[1])
    await user.click(await screen.findByRole("menuitem", { name: "Close others" }))
    expect(present().root).toMatchObject({ tabs: [{ ref: report("r2") }] })
  })
})

const pills = () => screen.getAllByRole("tab").filter((el) => el.hasAttribute("data-pill"))
const six = () =>
  stage({
    root: pane(
      "p1",
      ["r1", "r2", "r3", "r4", "r5", "r6"].map((id) => tab(report(id))),
    ),
  })

describe("overflow pill", () => {
  it("shows three pills and a '3 more' pill once there are more than four tabs", async () => {
    six()
    renderStage()
    await screen.findByRole("tab", { name: /3 more/ })
    expect(pills().filter((p) => p.getAttribute("aria-hidden") !== "true")).toHaveLength(3)
  })

  it("gives an active tab beyond the cut the last slot", async () => {
    stage({
      root: pane(
        "p1",
        ["r1", "r2", "r3", "r4", "r5", "r6"].map((id) => tab(report(id))),
        5,
      ),
    })
    renderStage()
    await screen.findByRole("tab", { name: /3 more/ })
    const shown = pills().filter((p) => p.getAttribute("aria-hidden") !== "true")
    expect(shown.map((p) => p.dataset.pill)).toEqual(["report:r1", "report:r2", "report:r6"])
    expect(shown[2]).toHaveAttribute("aria-selected", "true")
  })

  it("opens the tab list without changing the active tab and activates a pick", async () => {
    six()
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("tab", { name: /3 more/ }))
    expect((present().root as Pane).active).toBe(0)
    await user.click(await screen.findByRole("button", { name: "Report r5" }))
    expect((present().root as Pane).active).toBe(4)
  })

  it("lists only the tabs the strip hides", async () => {
    six()
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("tab", { name: /3 more/ }))
    expect(await screen.findByRole("button", { name: "Report r4" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Report r1" })).toBeNull()
    expect(screen.getAllByRole("button", { name: "Close tab" })).toHaveLength(3)
  })

  it("closes a tab from the list", async () => {
    six()
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("tab", { name: /3 more/ }))
    await user.click((await screen.findAllByRole("button", { name: "Close tab" }))[0])
    expect((present().root as Pane).tabs).toHaveLength(5)
  })

  it("the footer closes the tabs the assistant placed", async () => {
    stage({
      root: pane("p1", [
        tab(report("r1")),
        tab(report("r2"), { byAssistant: true }),
        tab(report("r3"), { byAssistant: true, pinned: true }),
        tab(report("r4"), { byAssistant: true }),
        tab(report("r5")),
        tab(report("r6")),
      ]),
    })
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("tab", { name: /3 more/ }))
    await user.click(
      await screen.findByRole("button", {
        name: "Close the 2 the assistant placed",
      }),
    )
    expect((present().root as Pane).tabs.map((t) => t.ref)).toEqual([
      report("r1"),
      report("r3"),
      report("r5"),
      report("r6"),
    ])
  })

  it("shows no overflow pill when everything fits", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))]) })
    metrics.value = {
      width: 400,
      pillWidths: [100, 100],
      chipWidth: 50,
      gap: 0,
    }
    renderStage()
    await screen.findAllByRole("tab")
    expect(screen.queryByRole("tab", { name: /more$/ })).toBeNull()
  })

  it("moves between pills with the arrow keys", async () => {
    stage({
      root: pane("p1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))]),
    })
    renderStage()
    const user = userEvent.setup()
    const first = (await screen.findAllByRole("tab"))[0]
    first.focus()
    await user.keyboard("{ArrowRight}")
    expect(screen.getAllByRole("tab")[1]).toHaveFocus()
  })
})

describe("split and more", () => {
  it("disables split on a one-tab pane", async () => {
    stage({ root: pane("p1", [tab(report("r1"))]) })
    renderStage()
    expect(await screen.findByRole("button", { name: "Split right" })).toBeDisabled()
  })

  it("disables split when the stage already holds four panes", async () => {
    stage({
      root: {
        type: "split",
        id: "s1",
        dir: "h",
        children: [
          { node: pane("p1", [tab(report("r1")), tab(report("r5"))]), size: 25 },
          ...["r2", "r3", "r4"].map((id, i) => ({
            node: pane(`p${i + 2}`, [tab(report(id))]),
            size: 25,
          })),
        ],
      },
    })
    renderStage()
    await screen.findAllByRole("tab")
    const strip = document.querySelector("[data-pane]:has([data-tabstrip=p1])") as HTMLElement
    expect(within(strip).getByRole("button", { name: "Split right" })).toBeDisabled()
  })

  it("splits the active tab of a two-tab pane into a pane on the right", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))], 1) })
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "Split right" }))
    expect(present().root).toMatchObject({
      type: "split",
      children: [
        { node: { tabs: [{ ref: report("r1") }] } },
        { node: { tabs: [{ ref: report("r2") }] } },
      ],
    })
  })

  it("the more menu closes the other tabs", async () => {
    stage({
      root: pane("p1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))], 1),
    })
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "More" }))
    await user.click(await screen.findByRole("menuitem", { name: "Close others" }))
    expect(present().root).toMatchObject({ tabs: [{ ref: report("r2") }] })
  })
})

describe("plus and pane interaction", () => {
  it("scopes the command palette to its pane", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    const user = userEvent.setup()
    const plus = await screen.findAllByRole("button", {
      name: "Add a tab to this pane",
    })
    await user.click(plus[1])
    expect(useShellStore.getState().paletteOpen).toBe(true)
    expect(useShellStore.getState().paletteTarget).toBe("p2")
  })

  it("a press inside a pane makes it the default target", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    const body = (await screen.findAllByRole("tab"))[1]
    fireEvent.pointerDown(body)
    expect(activeSlice(useLayoutStore.getState())!.lastPaneId).toBe("p2")
  })
})

describe("placeholder", () => {
  it("renders an unresolvable surface as a placeholder tab and body", async () => {
    stage({ root: pane("p1", [tab({ kind: "nope", id: "x1" })]) })
    renderStage()
    const pill = await screen.findByRole("tab")
    expect(pill).toHaveTextContent("nope.x1")
    expect(screen.getByText(/no longer exists/)).toBeTruthy()
    await userEvent.setup().click(screen.getByRole("button", { name: "Close tab" }))
    expect((present().root as Pane).tabs).toHaveLength(0)
  })
})

describe("small screen", () => {
  const setWidth = (w: number) =>
    Object.defineProperty(window, "innerWidth", {
      value: w,
      configurable: true,
      writable: true,
    })
  afterEach(() => setWidth(1024))

  it("shows only the target pane and follows an activation in another pane", async () => {
    setWidth(500)
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(1)
    expect(document.querySelector("[data-pane=p1]")).not.toBeNull()
    expect(document.querySelector("[data-gap]")).toBeNull()
    act(() => useLayoutStore.getState().activate(report("r2")))
    await screen.findByRole("tab", { name: /Report r2/ })
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(1)
    expect(document.querySelector("[data-pane=p2]")).not.toBeNull()
  })

  it("shows every pane on a wide screen", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(2)
    expect(document.querySelectorAll("[data-gap]")).toHaveLength(1)
  })
})

describe("resize", () => {
  it("dispatches rounded sizes at drag end", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    const group = groups.props.at(-1)!
    act(() => group.onLayoutChanged?.({ p1: 33.4, p2: 66.6 }, { isUserInteraction: true }))
    expect(present().root).toMatchObject({
      children: [{ size: 33 }, { size: 67 }],
    })
  })

  it("ignores programmatic echoes", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    act(() =>
      groups.props.at(-1)!.onLayoutChanged?.({ p1: 10, p2: 90 }, { isUserInteraction: false }),
    )
    expect(present().root).toMatchObject({
      children: [{ size: 60 }, { size: 40 }],
    })
  })
})

/** Drop a library entry on `target` as the stage's monitor would see it. */
function dropEntry(id: string, target: Record<string, unknown>) {
  const config = monitors.configs[monitors.configs.length - 1]
  const source = {
    data: {
      type: "entry",
      ref: report(id),
      desc: { kind: "report", reportId: id, projectId: "A" },
    },
  }
  expect(config.canMonitor?.({ source } as never)).toBe(true)
  act(() =>
    config.onDrop?.({
      source,
      location: { current: { dropTargets: [{ data: target }] } },
    } as never),
  )
}

describe("library entry drops", () => {
  it("an entry on an edge splits in one undo step", async () => {
    stage({ root: pane("p1", [tab(report("r1"))]) })
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r2", { type: "edge", paneId: "p1", edge: "right" })
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(2)
    act(() => useLayoutStore.getState().undo())
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(1)
  })

  it("an entry at the pane cap opens as a tab", async () => {
    stage({
      root: {
        type: "split",
        id: "s1",
        dir: "h",
        children: ["r1", "r2", "r3", "r4"].map((id, i) => ({
          node: pane(`p${i + 1}`, [tab(report(id))]),
          size: 25,
        })),
      },
    })
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r5", { type: "edge", paneId: "p2", edge: "left" })
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(4)
    expect(document.querySelectorAll("[data-tabstrip=p2] [data-pill]")).toHaveLength(2)
  })

  it("an entry already on the stage moves like a pill", async () => {
    stage(two(pane("p1", [tab(report("r1")), tab(report("r2"))]), pane("p2", [tab(report("r3"))])))
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r1", { type: "center", paneId: "p2" })
    expect(document.querySelectorAll("[data-tabstrip=p2] [data-pill]")).toHaveLength(2)
    expect(document.querySelectorAll("[data-tabstrip=p1] [data-pill]")).toHaveLength(1)
  })

  it("a pill takes an entry, so it lands beside that pill", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))]) })
    renderStage()
    await screen.findAllByRole("tab")
    const pill = document.querySelector('[data-pill="report:r2"]')!
    const target = monitors.targets.findLast((t) => t.element === pill)!
    const source = {
      data: {
        type: "entry",
        ref: report("r3"),
        desc: { kind: "report", reportId: "r3" },
      },
    }
    expect(target.canDrop?.({ source } as never)).toBe(true)
  })

  it("an entry on the empty stage opens as the first tab", async () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderStage()
    dropEntry("r1", { type: "stage" })
    expect(await screen.findAllByRole("tab")).toHaveLength(1)
  })
})

describe("pane states", () => {
  it("a deleted report shows the missing state and Close tab closes the tab", async () => {
    http.route("/api/v1/reports/r1", { detail: "Report not found" }, 404)
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))]) })
    renderStage()
    expect(await screen.findByText("This report no longer exists")).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole("button", { name: "Close tab" }))
    expect((present().root as Pane).tabs).toHaveLength(1)
  })

  it("a server error shows the error state, Details expands and Retry recovers", async () => {
    http.route("/api/v1/reports/r1", { detail: "Database exploded" }, 500)
    stage({ root: pane("p1", [tab(report("r1"))]) })
    renderStage()
    expect(await screen.findByText("Could not load this report")).toBeInTheDocument()
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: /Details/ }))
    expect(await screen.findByText("Database exploded")).toBeVisible()
    http.route("/api/v1/reports/r1", () => ({ id: "r1", name: "Report r1", project_id: "A" }))
    await user.click(screen.getByRole("button", { name: "Retry" }))
    expect(await screen.findByText("report pane")).toBeInTheDocument()
  })

  it("closing the last tab shows the empty stage and no pane", async () => {
    stage({ root: pane("p1", [tab(report("r1"))]) })
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    const user = userEvent.setup()
    ;(await screen.findByRole("tab")).focus()
    await user.keyboard("{Delete}")
    expect(await screen.findByText("home here")).toBeInTheDocument()
    expect(document.querySelector("[data-empty-stage]")).toBeInTheDocument()
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(0)
  })

  it("Delete inside the tab rename input edits the name and keeps the tab", async () => {
    http.route("/api/v1/projects/A", {
      id: "A",
      name: "Alpha",
      effective_role: "owner",
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    stage({ root: pane("p1", [tab({ kind: "map", id: "m1" }), tab(report("r1"))]) })
    renderStage()
    expect(await screen.findByText("Plan")).toBeInTheDocument()
    act(() => useRenameStore.getState().startRename({ kind: "map", key: "m1", where: "tab" }))
    const input = await screen.findByRole("textbox", { name: "Rename tab" })
    input.focus()
    await userEvent.setup().keyboard("{Delete}")
    expect((present().root as Pane).tabs).toHaveLength(2)
  })
})

describe("empty stage", () => {
  it("fills one card with the empty content, which takes a dropped entry", async () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    expect(screen.getByText("home here").closest("[data-empty-stage]")).toBeInTheDocument()
    expect(document.querySelectorAll("[data-pane]")).toHaveLength(0)
    dropEntry("r1", { type: "stage" })
    expect(await screen.findAllByRole("tab")).toHaveLength(1)
    expect(screen.queryByText("home here")).not.toBeInTheDocument()
  })

  it("has a Home header whose + opens the palette for the stage", async () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    expect(screen.getByRole("tab", { name: "Home" })).toHaveAttribute("aria-selected", "true")
    await userEvent.setup().click(screen.getByRole("button", { name: "Add a tab to this pane" }))
    expect(useShellStore.getState().paletteOpen).toBe(true)
    expect(useShellStore.getState().paletteTarget).toBeNull()
  })

  it("lights the card while picking, since a pick replaces it", () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    const card = screen.getByText("home here").closest("[data-empty-stage]")
    expect(card).not.toHaveAttribute("data-target")
    let release = () => {}
    act(() => {
      release = beginPicking()
    })
    expect(card).toHaveAttribute("data-target")
    act(() => release())
    expect(card).not.toHaveAttribute("data-target")
  })
})

describe("picking light", () => {
  it("lights only the target pane while picking and none after release", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    useLayoutStore.getState().touchPane("p2")
    renderStage()
    await screen.findAllByRole("tab")
    const lit = () =>
      [...document.querySelectorAll("[data-pane][data-target]")].map((e) =>
        e.getAttribute("data-pane"),
      )
    expect(lit()).toEqual([])
    let release = () => {}
    let releaseSecond = () => {}
    act(() => {
      release = beginPicking()
      releaseSecond = beginPicking()
    })
    expect(lit()).toEqual(["p2"])
    act(() => release())
    expect(lit()).toEqual(["p2"])
    act(() => releaseSecond())
    expect(lit()).toEqual([])
  })
})

describe("an assistant layout", () => {
  const tabNames = () => {
    const root = present()?.root
    return root?.type === "pane" ? root.tabs.map((t) => t.ref.id) : []
  }

  beforeEach(() => {
    resetController()
    localStorage.clear()
    localStorage.setItem("pypsa-assistant-layout", JSON.stringify({ s1: [] }))
    stage({ root: pane("p1", [tab(report("r1"))]) })
  })

  it("is in place after a turn, with no New layout ready prompt", async () => {
    renderStage()
    await screen.findAllByRole("tab")
    act(() =>
      layoutCallbacks("A", "s1").onLayout(
        {
          type: "layout",
          layout: {
            type: "pane",
            active: 0,
            tabs: [{ kind: "report", id: "r2" }],
            continues: { kind: "report", id: "r1" },
          },
          adds: null,
          lines: ["Swapped the report"],
        },
        "k1:0",
      ),
    )
    expect(screen.queryByText("New layout ready")).toBeNull()
    expect(tabNames()).toContain("r2")
  })
})
