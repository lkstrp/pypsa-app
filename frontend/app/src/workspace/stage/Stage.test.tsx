import { act, fireEvent, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useShellStore } from "@/shell/store"
import { activeSlice, useLayoutStore } from "../layout/store"
import { resetLayoutStore } from "../layout/test-support"
import type { Layout, Pane, SurfaceRef, Tab } from "../layout/model"
import type { StripMetrics } from "./use-strip-metrics"
import { Stage } from "./Stage"

vi.mock("@/features/reports/ReportTab", () => ({
  default: () => <p>report pane</p>,
}))
vi.mock("@/features/map/MapTab", () => ({ default: () => <p>map pane</p> }))

const metrics = vi.hoisted(() => ({ value: null as StripMetrics | null }))
vi.mock("./use-strip-metrics", () => ({ useStripMetrics: () => metrics.value }))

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
  for (const id of ["r1", "r2", "r3"])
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
