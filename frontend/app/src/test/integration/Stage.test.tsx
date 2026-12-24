import { act, fireEvent, screen, within } from "@testing-library/react"
import { mapDoc, reportDoc } from "@/test/fixtures/documents"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { queryClient } from "@/lib/api/query-client"
import { projectKeys } from "@/lib/api/queries"
import { EMPTY_CONTENTS, PROJECT, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useShellStore } from "@/shell/store"
import { activeSlice, useLayoutStore } from "@/workspace/layout/store"
import { beginPicking } from "@/workspace/stage/picking"
import { highlightTab } from "@/workspace/highlight"
import { useRenameStore } from "@/workspace/rename"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import type { Group, SurfaceRef, Tab } from "@/workspace/layout/model"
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
    onDragStart?: (a: never) => void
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
const group = (id: string, tabs: Tab[], active = 0): Group => ({
  id,
  tabs,
  active,
  size: 100,
})

function stage(groups: Group[]) {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("A")
  const size = Math.floor(100 / groups.length)
  const sized = groups.map((g, i) => ({
    ...g,
    size: i === 0 ? 100 - size * (groups.length - 1) : size,
  }))
  expect(useLayoutStore.getState().applyLink({ groups: sized })).toBe(true)
}
const two = (left: Group, right: Group): Group[] => [left, right]
const cards = () => [...document.querySelectorAll("[data-group-id]")]
const present = () => activeSlice(useLayoutStore.getState())!.history.present

let http: FetchStub
const renderStage = () => renderApp(<Stage empty={null} />, { stub: http })

beforeEach(() => {
  http = stubFetch()
  for (const id of ["r1", "r2", "r3", "r4", "r5", "r6"])
    http.route(`/api/v1/projects/A/documents/${id}`, () =>
      reportDoc({ id, name: `Report ${id}`, project_id: "A" }),
    )
  http.route("/api/v1/projects/A", { ...PROJECT, id: "A" })
  http.route("/api/v1/projects/A/documents/m1", () => mapDoc({ name: "Plan", project_id: "A" }))
  queryClient.clear()
  metrics.value = null
  groups.props.length = 0
  useShellStore.setState(useShellStore.getInitialState())
})

describe("cards", () => {
  it("names each group's card region by its place from the left", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()

    const regions = await screen.findAllByRole("region", { name: /^Tab group/ })
    expect(regions.map((r) => r.getAttribute("aria-label"))).toEqual(["Tab group 1", "Tab group 2"])
    expect(await within(regions[0]).findByRole("tab", { name: /Report r1/ })).toBeInTheDocument()
    expect(await within(regions[1]).findByRole("tab", { name: /Report r2/ })).toBeInTheDocument()
  })
})

describe("pills", () => {
  it("renders one per tab, marks the active one, shows the pin glyph and the assistant dot", async () => {
    stage([
      group(
        "g1",
        [tab(report("r1"), { pinned: true }), tab(report("r2"), { byAssistant: true })],
        1,
      ),
    ])
    renderStage()
    const tabs = await screen.findAllByRole("tab")
    expect(tabs).toHaveLength(2)
    expect(tabs[1]).toHaveAttribute("aria-selected", "true")
    expect(within(tabs[0]).getByLabelText("Pinned")).toBeTruthy()
    expect(within(tabs[1]).getByLabelText("Placed by the assistant")).toBeTruthy()
    expect(await within(tabs[0]).findByText("Report r1")).toBeTruthy()
  })

  it("mounts only the active surface", async () => {
    stage([group("g1", [tab(report("r1")), tab({ kind: "map", id: "m1" })], 0)])
    renderStage()
    expect(await screen.findByText("report pane")).toBeTruthy()
    expect(screen.queryByText("map pane")).toBeNull()
  })

  it("the context menu pins, closes and closes others", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))])])
    renderStage()
    const user = userEvent.setup()
    const pill = (await screen.findAllByRole("tab"))[1]
    fireEvent.contextMenu(pill)
    await user.click(await screen.findByRole("menuitem", { name: "Pin" }))
    expect(present().groups[0]).toMatchObject({
      tabs: [{}, { pinned: true }, {}],
    })

    fireEvent.contextMenu(screen.getAllByRole("tab")[1])
    await user.click(await screen.findByRole("menuitem", { name: "Unpin" }))
    expect(present().groups[0]).toMatchObject({
      tabs: [{}, { pinned: false }, {}],
    })

    fireEvent.contextMenu(screen.getAllByRole("tab")[1])
    await user.click(await screen.findByRole("menuitem", { name: "Close others" }))
    expect(present().groups[0]).toMatchObject({
      tabs: [{ ref: report("r2") }],
    })
  })
})

describe("the Project tab", () => {
  it("is offered Pin in its pill menu like any tab", async () => {
    stage([group("g1", [tab({ kind: "library", id: "" })])])
    renderStage()
    const user = userEvent.setup()
    fireEvent.contextMenu(await screen.findByRole("tab", { name: /Project/ }))
    await user.click(await screen.findByRole("menuitem", { name: "Pin" }))
    expect(present().groups[0].tabs[0].pinned).toBe(true)
  })
})

describe("move to new group", () => {
  it("moves the tab into a group on the right of its own", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2"))])])
    renderStage()
    const user = userEvent.setup()
    fireEvent.contextMenu((await screen.findAllByRole("tab"))[0])
    await user.click(await screen.findByRole("menuitem", { name: "Move to new group" }))
    expect(present().groups.map((g) => g.tabs.map((t) => t.ref))).toEqual([
      [report("r2")],
      [report("r1")],
    ])
  })

  const disabled = async () =>
    expect(await screen.findByRole("menuitem", { name: "Move to new group" })).toHaveAttribute(
      "aria-disabled",
      "true",
    )

  it("is disabled for a sole tab", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    fireEvent.contextMenu((await screen.findAllByRole("tab"))[0])
    await disabled()
  })

  it("is disabled at the cap", async () => {
    stage(
      two(
        group("g1", [tab(report("r1")), tab(report("r2"))]),
        group("g2", [tab(report("r3")), tab(report("r4"))]),
      ),
    )
    useLayoutStore.setState((s) => ({ frame: { ...s.frame, maxGroups: 2 } }))
    renderStage()
    fireEvent.contextMenu((await screen.findAllByRole("tab"))[0])
    await disabled()
  })
})

const pills = () => screen.getAllByRole("tab").filter((el) => el.hasAttribute("data-pill"))
const six = () =>
  stage([
    group(
      "g1",
      ["r1", "r2", "r3", "r4", "r5", "r6"].map((id) => tab(report(id))),
    ),
  ])

describe("overflow pill", () => {
  it("shows three pills and a '3 more' pill once there are more than four tabs", async () => {
    six()
    renderStage()
    await screen.findByRole("tab", { name: /3 more/ })
    expect(pills().filter((p) => p.getAttribute("aria-hidden") !== "true")).toHaveLength(3)
  })

  it("marks the overflow pill for a highlighted tab it hides, and no pill for one not open", async () => {
    six()
    renderStage()
    const more = await screen.findByRole("tab", { name: /3 more/ })
    expect(more).not.toHaveAttribute("data-highlighted")
    act(() => highlightTab("report:r5"))
    expect(more).toHaveAttribute("data-highlighted")
    expect(pills().filter((p) => p.hasAttribute("data-highlighted"))).toHaveLength(0)
    act(() => highlightTab("report:r1"))
    expect(more).not.toHaveAttribute("data-highlighted")
    expect(pills().filter((p) => p.hasAttribute("data-highlighted"))).toHaveLength(1)
    act(() => highlightTab("report:nope"))
    expect(more).not.toHaveAttribute("data-highlighted")
    expect(pills().filter((p) => p.hasAttribute("data-highlighted"))).toHaveLength(0)
    act(() => highlightTab(null))
  })

  it("gives an active tab beyond the cut the last slot", async () => {
    stage([
      group(
        "g1",
        ["r1", "r2", "r3", "r4", "r5", "r6"].map((id) => tab(report(id))),
        5,
      ),
    ])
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
    expect(present().groups[0].active).toBe(0)
    await user.click(await screen.findByRole("button", { name: "Report r5" }))
    expect(present().groups[0].active).toBe(4)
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
    expect(present().groups[0].tabs).toHaveLength(5)
  })

  it("the footer closes the tabs the assistant placed", async () => {
    stage([
      group("g1", [
        tab(report("r1")),
        tab(report("r2"), { byAssistant: true }),
        tab(report("r3"), { byAssistant: true, pinned: true }),
        tab(report("r4"), { byAssistant: true }),
        tab(report("r5")),
        tab(report("r6")),
      ]),
    ])
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("tab", { name: /3 more/ }))
    await user.click(
      await screen.findByRole("button", {
        name: "Close the 2 the assistant placed",
      }),
    )
    expect(present().groups[0].tabs.map((t) => t.ref)).toEqual([
      report("r1"),
      report("r3"),
      report("r5"),
      report("r6"),
    ])
  })

  it("shows no overflow pill when everything fits", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2"))])])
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
    stage([group("g1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))])])
    renderStage()
    const user = userEvent.setup()
    const first = (await screen.findAllByRole("tab"))[0]
    first.focus()
    await user.keyboard("{ArrowRight}")
    expect(screen.getAllByRole("tab")[1]).toHaveFocus()
  })
})

describe("more menu", () => {
  it("the more menu closes the other tabs", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2")), tab(report("r3"))], 1)])
    renderStage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "More" }))
    await user.click(await screen.findByRole("menuitem", { name: "Close others" }))
    expect(present().groups[0]).toMatchObject({
      tabs: [{ ref: report("r2") }],
    })
  })
})

describe("plus and group interaction", () => {
  it("scopes the command palette to its group", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    const user = userEvent.setup()
    const plus = await screen.findAllByRole("button", {
      name: "Add a tab to this group",
    })
    await user.click(plus[1])
    expect(useShellStore.getState().paletteOpen).toBe(true)
    expect(useShellStore.getState().paletteTarget).toBe("g2")
  })

  it("a press inside a group makes it the default target", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    const body = (await screen.findAllByRole("tab"))[1]
    fireEvent.pointerDown(body)
    expect(activeSlice(useLayoutStore.getState())!.focusedGroupId).toBe("g2")
  })
})

describe("placeholder", () => {
  it("renders an unresolvable surface as a placeholder tab and body", async () => {
    stage([group("g1", [tab({ kind: "nope", id: "x1" })])])
    renderStage()
    const pill = await screen.findByRole("tab")
    expect(pill).toHaveTextContent("nope.x1")
    expect(screen.getByText(/no longer exists/)).toBeTruthy()
    await userEvent.setup().click(screen.getByRole("button", { name: "Close tab" }))
    expect(present().groups).toHaveLength(0)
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

  it("shows only the target group and follows an activation in another group", async () => {
    setWidth(500)
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect(cards()).toHaveLength(1)
    expect(document.querySelector("[data-group-id=g1]")).not.toBeNull()
    act(() => useLayoutStore.getState().activate(report("r2")))
    await screen.findByRole("tab", { name: /Report r2/ })
    expect(cards()).toHaveLength(1)
    expect(document.querySelector("[data-group-id=g2]")).not.toBeNull()
  })

  it("shows every group on a wide screen", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect(cards()).toHaveLength(2)
  })
})

describe("resize", () => {
  it("dispatches rounded sizes at drag end", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    const row = groups.props.at(-1)!
    act(() => row.onLayoutChanged?.({ g1: 33.4, g2: 66.6 }, { isUserInteraction: true }))
    expect(present().groups.map((g) => g.size)).toEqual([33, 67])
  })

  it("ignores programmatic echoes", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    act(() =>
      groups.props.at(-1)!.onLayoutChanged?.({ g1: 10, g2: 90 }, { isUserInteraction: false }),
    )
    expect(present().groups.map((g) => g.size)).toEqual([50, 50])
  })

  it("renders two groups as two cards with a handle between", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect([...cards()].map((e) => e.getAttribute("data-group-id"))).toEqual(["g1", "g2"])
    expect(screen.getAllByRole("separator")).toHaveLength(1)
  })

  it("feeds the row width to the store", async () => {
    const observed: ((e: unknown[]) => void)[] = []
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: (e: unknown[]) => void) {
          observed.push(cb)
        }
        observe() {}
        disconnect() {}
      },
    )
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    await screen.findAllByRole("tab")
    act(() => observed.forEach((cb) => cb([{ contentRect: { width: 1234.4 } }])))
    expect(useLayoutStore.getState().frame.stageWidth).toBe(1234)
    vi.unstubAllGlobals()
  })
})

/** Drop a library entry on `target` as the stage's monitor would see it. */
function dropEntry(id: string, target: Record<string, unknown>, type = "entry") {
  const config = monitors.configs.findLast((c) => c.canMonitor && c.onDrop && !c.onDragStart)!
  const source = {
    data: {
      type,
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
  it("an entry on the right workspace edge creates a group in one undo step", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r2", { type: "edge", side: "right" })
    expect(cards()).toHaveLength(2)
    expect(present().groups[1].tabs[0].ref).toEqual(report("r2"))
    act(() => useLayoutStore.getState().undo())
    expect(cards()).toHaveLength(1)
  })

  it("an entry dropped on a pill opens at that index in one undo step", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2"))])])
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r5", { type: "pill", groupId: "g1", index: 0 })
    expect(present().groups[0].tabs.map((t) => t.ref.id)).toEqual(["r5", "r1", "r2"])
    act(() => useLayoutStore.getState().undo())
    expect(present().groups[0].tabs.map((t) => t.ref.id)).toEqual(["r1", "r2"])
  })

  it("an entry edge drop at the cap is refused", async () => {
    stage(["r1", "r2", "r3"].map((id, i) => group(`g${i + 1}`, [tab(report(id))])))
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r5", { type: "edge", side: "left" })
    expect(cards()).toHaveLength(3)
    expect(present().groups.flatMap((g) => g.tabs)).toHaveLength(3)
  })

  it("an entry dropped on another group's tail opens there", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r5", { type: "tail", groupId: "g2" })
    expect(present().groups[1].tabs.map((t) => t.ref.id)).toEqual(["r2", "r5"])
  })

  it("a pill dropped on another group's tail moves the tab", async () => {
    stage(
      two(group("g1", [tab(report("r1")), tab(report("r2"))]), group("g2", [tab(report("r3"))])),
    )
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r1", { type: "tail", groupId: "g2" }, "pill")
    expect(present().groups.map((g) => g.tabs.map((t) => t.ref.id))).toEqual([["r2"], ["r3", "r1"]])
  })

  it("moving a group's last tab away removes its card", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r1", { type: "tail", groupId: "g2" }, "pill")
    expect(cards()).toHaveLength(1)
  })

  it("edge zones show only while dragging and only below the cap", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    renderStage()
    await screen.findAllByRole("tab")
    expect(document.querySelector("[data-workspace-edge]")).toBeNull()
    const config = monitors.configs[monitors.configs.length - 1]
    const source = { data: { type: "pill", ref: report("r1") } }
    const start = monitors.configs.filter((c) => c.onDragStart)
    expect(start.length).toBeGreaterThan(0)
    act(() => start.forEach((c) => c.onDragStart?.({ source } as never)))
    expect(document.querySelectorAll("[data-workspace-edge]")).toHaveLength(1)
    expect(document.querySelector("[data-workspace-edge=left]")).toBeNull()
    expect(document.querySelector("[data-workspace-edge=right]")).not.toBeNull()
    // Below the tab strips, so a drop on the first pill reorders instead of splitting.
    expect(document.querySelector("[data-workspace-edge=right]")!.className).toMatch(
      /\btop-10\.5\b/,
    )
    act(() =>
      config.onDrop?.({
        source,
        location: { current: { dropTargets: [] } },
      } as never),
    )
    act(() =>
      monitors.configs.forEach((c) =>
        c.onDrop?.({
          source,
          location: { current: { dropTargets: [] } },
        } as never),
      ),
    )
    expect(document.querySelector("[data-workspace-edge]")).toBeNull()
  })

  it("an entry already on the stage moves like a pill", async () => {
    stage(
      two(group("g1", [tab(report("r1")), tab(report("r2"))]), group("g2", [tab(report("r3"))])),
    )
    renderStage()
    await screen.findAllByRole("tab")
    dropEntry("r1", { type: "center", groupId: "g2" })
    expect(document.querySelectorAll("[data-tabstrip=g2] [data-pill]")).toHaveLength(2)
    expect(document.querySelectorAll("[data-tabstrip=g1] [data-pill]")).toHaveLength(1)
  })

  it("a pill takes an entry, so it lands beside that pill", async () => {
    stage([group("g1", [tab(report("r1")), tab(report("r2"))])])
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
    http.route("/api/v1/projects/A/documents/r1", { detail: "Report not found" }, 404)
    stage([group("g1", [tab(report("r1")), tab(report("r2"))])])
    renderStage()
    expect(await screen.findByText("This report no longer exists")).toBeInTheDocument()
    await userEvent.setup().click(screen.getByRole("button", { name: "Close tab" }))
    expect(present().groups[0].tabs).toHaveLength(1)
  })

  it("a server error shows the error state, Details expands and Retry recovers", async () => {
    http.route("/api/v1/projects/A/documents/r1", { detail: "Database exploded" }, 500)
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    expect(await screen.findByText("Could not load this report")).toBeInTheDocument()
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: /Details/ }))
    expect(await screen.findByText("Database exploded")).toBeVisible()
    http.route("/api/v1/projects/A/documents/r1", () =>
      reportDoc({ id: "r1", name: "Report r1", project_id: "A" }),
    )
    await user.click(screen.getByRole("button", { name: "Retry" }))
    expect(await screen.findByText("report pane")).toBeInTheDocument()
  })

  it("closing the last tab shows the empty stage and no group", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    const user = userEvent.setup()
    ;(await screen.findByRole("tab")).focus()
    await user.keyboard("{Delete}")
    expect(await screen.findByText("home here")).toBeInTheDocument()
    expect(document.querySelector("[data-empty-stage]")).toBeInTheDocument()
    expect(cards()).toHaveLength(0)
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
    stage([group("g1", [tab({ kind: "map", id: "m1" }), tab(report("r1"))])])
    renderStage()
    expect(await screen.findByText("Plan")).toBeInTheDocument()
    act(() => useRenameStore.getState().startRename({ kind: "map", key: "m1", where: "tab" }))
    const input = await screen.findByRole("textbox", { name: "Rename tab" })
    input.focus()
    await userEvent.setup().keyboard("{Delete}")
    expect(present().groups[0].tabs).toHaveLength(2)
  })
})

describe("undo and redo", () => {
  const button = (name: "Undo" | "Redo") => screen.getByRole("button", { name })
  const inGroup = (n: number) => within(screen.getByRole("region", { name: `Tab group ${n}` }))
  const addR2 = () =>
    useLayoutStore.getState().applyLink({
      groups: [group("g1", [tab(report("r1")), tab(report("r2"))], 1)],
    })
  const openRight = (id: string) =>
    act(() => useLayoutStore.getState().newGroup(report(id), "right", null))
  const tabNames = () => screen.queryAllByRole("tab").map((t) => t.textContent)
  const noButtons = () => {
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Redo" })).not.toBeInTheDocument()
  }
  it("is hidden on a fresh history", async () => {
    stage([group("g1", [tab(report("r1"))])])
    useLayoutStore.setState((s) => ({
      projects: {
        ...s.projects,
        A: { ...s.projects.A, history: { ...s.projects.A.history, past: [], future: [] } },
      },
    }))
    renderStage()
    await screen.findByRole("tab", { name: /Report r1/ })
    noButtons()
  })

  it("shows both after one layout change, redo dimmed", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    await screen.findByRole("tab", { name: /Report r1/ })
    expect(button("Undo")).toBeEnabled()
    expect(button("Redo")).toBeDisabled()
  })

  it("sits in the last group only and moves when a group opens to its right", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    await screen.findByRole("tab", { name: /Report r1/ })
    expect(inGroup(1).getByRole("button", { name: "Undo" })).toBeInTheDocument()

    openRight("r2")
    expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1)
    expect(screen.getAllByRole("button", { name: "Redo" })).toHaveLength(1)
    expect(inGroup(2).getByRole("button", { name: "Undo" })).toBeInTheDocument()
    expect(inGroup(2).getByRole("button", { name: "Redo" })).toBeInTheDocument()
  })

  it("restores the layout by undo then redo clicks", async () => {
    stage([group("g1", [tab(report("r1"))])])
    openRight("r2")
    renderStage()
    await screen.findByRole("tab", { name: /Report r2/ })
    const before = present()

    await userEvent.click(button("Undo"))
    expect(cards()).toHaveLength(1)
    await userEvent.click(button("Redo"))
    expect(present()).toEqual(before)
    expect(cards()).toHaveLength(2)
  })

  it("leaves both enabled after a partial undo", async () => {
    stage([group("g1", [tab(report("r1"))])])
    addR2()
    renderStage()
    await screen.findByRole("tab", { name: /Report r2/ })

    await userEvent.click(button("Undo"))
    expect(button("Undo")).toBeEnabled()
    expect(button("Redo")).toBeEnabled()
  })

  it("has no buttons with no group open", async () => {
    stage([group("g1", [tab(report("r1"))])])
    renderStage()
    await screen.findByRole("tab", { name: /Report r1/ })

    await userEvent.click(button("Undo"))
    expect(tabNames()).toEqual(["Home"])
    noButtons()
  })

  it("is left to the title bar below md", async () => {
    Object.defineProperty(window, "innerWidth", { value: 500, configurable: true, writable: true })
    try {
      stage([group("g1", [tab(report("r1"))])])
      renderStage()
      await screen.findByRole("tab", { name: /Report r1/ })
      noButtons()
    } finally {
      Object.defineProperty(window, "innerWidth", { value: 1024, configurable: true })
    }
  })

  it("asks before Undo closes a surface with unsaved edits", async () => {
    stage([group("g1", [tab(report("r1"))])])
    addR2()
    act(() => useLayoutStore.getState().markDirty("A", report("r2")))
    renderStage()
    await screen.findByRole("tab", { name: /Report r2/ })

    await userEvent.click(button("Undo"))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
    expect(present().groups[0].tabs).toHaveLength(2)
    useDialogStore.setState({ open: null })
  })
})

describe("empty stage", () => {
  it("fills one card with the empty content, which takes a dropped entry", async () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    expect(screen.getByText("home here").closest("[data-empty-stage]")).toBeInTheDocument()
    expect(cards()).toHaveLength(0)
    dropEntry("r1", { type: "stage" })
    expect(await screen.findAllByRole("tab")).toHaveLength(1)
    expect(screen.queryByText("home here")).not.toBeInTheDocument()
  })

  it("has a Home header whose + opens the palette for the stage", async () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("A")
    renderApp(<Stage empty={<p>home here</p>} />, { stub: http })
    expect(screen.getByRole("tab", { name: "Home" })).toHaveAttribute("aria-selected", "true")
    await userEvent.setup().click(screen.getByRole("button", { name: "Add a tab to this group" }))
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
  it("lights only the target group while picking and none after release", async () => {
    stage(two(group("g1", [tab(report("r1"))]), group("g2", [tab(report("r2"))])))
    useLayoutStore.getState().focusGroup("g2")
    renderStage()
    await screen.findAllByRole("tab")
    const lit = () =>
      [...document.querySelectorAll("[data-group-id][data-target]")].map((e) =>
        e.getAttribute("data-group-id"),
      )
    expect(lit()).toEqual([])
    let release = () => {}
    let releaseSecond = () => {}
    act(() => {
      release = beginPicking()
      releaseSecond = beginPicking()
    })
    expect(lit()).toEqual(["g2"])
    act(() => release())
    expect(lit()).toEqual(["g2"])
    act(() => releaseSecond())
    expect(lit()).toEqual([])
  })
})

describe("an assistant layout", () => {
  const tabNames = () => {
    const groups = present().groups
    return groups.length === 1 ? groups[0].tabs.map((t) => t.ref.id) : []
  }

  beforeEach(() => {
    resetController()
    localStorage.clear()
    localStorage.setItem("pypsa-assistant-turns", JSON.stringify({ s1: {} }))
    stage([group("g1", [tab(report("r1"))])])
  })

  it("is in place after a turn, with no New layout ready prompt", async () => {
    queryClient.setQueryData(projectKeys.contents("A"), {
      ...EMPTY_CONTENTS,
      reports: [
        {
          id: "r2",
          slug: "r2",
          name: "R2",
          network_paths: [],
          created_at: "",
          updated_at: "",
        },
      ],
    })
    renderStage()
    await screen.findAllByRole("tab")
    act(() =>
      layoutCallbacks("A", "s1").onLayoutPart("k1", {
        type: "layout",
        layout: {
          type: "pane",
          active: 0,
          tabs: [{ kind: "report", id: "r2" }],
        },
        adds: [{ surface: { kind: "report", id: "r2" }, slot: "main", anchor: null }],
      }),
    )
    expect(screen.queryByText("New layout ready")).toBeNull()
    expect(tabNames()).toContain("r2")
  })
})
