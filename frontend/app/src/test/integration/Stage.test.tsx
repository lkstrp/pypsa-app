import { act, fireEvent, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useShellStore } from "@/shell/store"
import { activeSlice, useLayoutStore } from "@/workspace/layout/store"
import { beginPicking } from "@/workspace/stage/picking"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import type { Layout, Pane, SurfaceRef, Tab } from "@/workspace/layout/model"
import type { StripMetrics } from "@/workspace/stage/use-strip-metrics"
import { Stage } from "@/workspace/stage/Stage"
import { resetController } from "@/workspace/assistant-layout/controller"
import { setPending } from "@/workspace/assistant-layout/pending"
import { isInUse } from "@/workspace/stage/in-use"

vi.mock("@/features/reports/ReportTab", () => ({
  default: () => <p>report pane</p>,
}))
vi.mock("@/features/map/MapTab", () => ({ default: () => <p>map pane</p> }))

const metrics = vi.hoisted(() => ({ value: null as StripMetrics | null }))
vi.mock("@/workspace/stage/use-strip-metrics", () => ({ useStripMetrics: () => metrics.value }))

// Capture the splitter's callbacks so a drag end can be simulated; jsdom has no layout to drag.
const groups = vi.hoisted(() => ({
  props: [] as { onLayoutChanged?: (l: Record<string, number>, m?: unknown) => void }[],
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
const pane = (id: string, tabs: Tab[], active = 0): Pane => ({ type: "pane", id, tabs, active })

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
const renderStage = () => renderApp(<Stage />, { stub: http })

beforeEach(() => {
  http = stubFetch()
  for (const id of ["r1", "r2", "r3", "r4", "r5"])
    http.route(`/api/v1/reports/${id}`, () => ({ id, name: `Report ${id}`, project_id: "A" }))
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
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))]) })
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

describe("overflow chip", () => {
  it("lists the tabs that do not fit and activates one on pick", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))]) })
    metrics.value = { width: 150, pillWidths: [100, 100, 100], chipWidth: 50, gap: 0 }
    renderStage()
    const user = userEvent.setup()
    expect(screen.getAllByRole("tab")).toHaveLength(1)
    await user.click(await screen.findByRole("button", { name: "2 more" }))
    expect(await screen.findByRole("menuitem", { name: "Report r2" })).toBeTruthy()
    await user.click(await screen.findByRole("menuitem", { name: "Report r3" }))
    expect((present().root as Pane).active).toBe(2)
    // The active tab is never the one that overflows.
    expect(screen.getAllByRole("tab")[0]).toHaveAttribute("aria-selected", "true")
  })

  it("shows no chip when everything fits", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))]) })
    metrics.value = { width: 400, pillWidths: [100, 100], chipWidth: 50, gap: 0 }
    renderStage()
    await screen.findAllByRole("tab")
    expect(screen.queryByRole("button", { name: /more$/ })).toBeNull()
  })
})

describe("plus and pane interaction", () => {
  it("scopes the command palette to its pane", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    const user = userEvent.setup()
    const plus = await screen.findAllByRole("button", { name: "Open in this pane" })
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

describe("in use", () => {
  it("counts the tab a press switches to as in use", async () => {
    stage({ root: pane("p1", [tab(report("r1")), tab(report("r2"))]) })
    renderStage()
    const pills = await screen.findAllByRole("tab")
    fireEvent.pointerDown(pills[1])
    fireEvent.click(pills[1])
    expect((present().root as Pane).active).toBe(1)
    expect(isInUse("A", report("r2"), present())).toBe(true)
  })
})

describe("placeholder", () => {
  it("renders an unresolvable surface as a placeholder tab and body", async () => {
    stage({ root: pane("p1", [tab({ kind: "nope", id: "x1" })]) })
    renderStage()
    const pill = await screen.findByRole("tab")
    expect(pill).toHaveTextContent("nope.x1")
    expect(screen.getByText("This item is unavailable")).toBeTruthy()
    await userEvent.setup().click(screen.getByRole("button", { name: "Close" }))
    expect((present().root as Pane).tabs).toHaveLength(0)
  })
})

describe("small screen", () => {
  const setWidth = (w: number) =>
    Object.defineProperty(window, "innerWidth", { value: w, configurable: true, writable: true })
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
    expect(present().root).toMatchObject({ children: [{ size: 33 }, { size: 67 }] })
  })

  it("ignores programmatic echoes", async () => {
    stage(two(pane("p1", [tab(report("r1"))]), pane("p2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    act(() =>
      groups.props.at(-1)!.onLayoutChanged?.({ p1: 10, p2: 90 }, { isUserInteraction: false }),
    )
    expect(present().root).toMatchObject({ children: [{ size: 60 }, { size: 40 }] })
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
      data: { type: "entry", ref: report("r3"), desc: { kind: "report", reportId: "r3" } },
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

describe("New layout ready chip", () => {
  const held = () =>
    setPending("A", {
      key: "k1",
      sessionId: "s1",
      part: {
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
    })
  const tabNames = () => {
    const root = present()?.root
    return root?.type === "pane" ? root.tabs.map((t) => t.ref.id) : []
  }

  beforeEach(() => {
    resetController()
    localStorage.clear()
    stage({ root: pane("p1", [tab(report("r1"))]) })
  })

  it("is absent until a layout is held, then announces politely", async () => {
    renderStage()
    await screen.findAllByRole("tab")
    expect(screen.queryByText("New layout ready")).toBeNull()
    act(() => held())
    const chip = screen.getByText("New layout ready").closest("[aria-live]")
    expect(chip).toHaveAttribute("aria-live", "polite")
    expect(within(chip as HTMLElement).getByRole("button", { name: "Apply" })).toBeVisible()
    expect(within(chip as HTMLElement).getByRole("button", { name: "Dismiss" })).toBeVisible()
  })

  it("Apply puts the held layout on the stage and the chip goes", async () => {
    renderStage()
    await screen.findAllByRole("tab")
    act(() => held())
    await userEvent.click(screen.getByRole("button", { name: "Apply" }))
    expect(tabNames()).toContain("r2")
    expect(screen.queryByText("New layout ready")).toBeNull()
  })

  it("Dismiss hides the chip and leaves the layout as it was", async () => {
    renderStage()
    await screen.findAllByRole("tab")
    act(() => held())
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }))
    expect(tabNames()).toEqual(["r1"])
    expect(screen.queryByText("New layout ready")).toBeNull()
  })
})
