import { afterEach, describe, expect, it } from "vitest"
import type { TabDescriptor } from "./kinds"
import { descOf, refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore, seedTabs } from "./layout/test-support"
import { focusedReportId } from "./assistant-layout/wire"
import { resetAttention, show } from "./attention"
import { tabKey } from "./codec"
import { openReportIds, viewContext } from "./view-context"

const P = "p1"
const net: TabDescriptor = { kind: "network", path: "a.nc", projectId: P }
const rep1: TabDescriptor = { kind: "report", reportId: "r1", projectId: P }
const rep2: TabDescriptor = { kind: "report", reportId: "r2", projectId: P }
const run: TabDescriptor = { kind: "run", runId: "u1", projectId: P }

afterEach(() => {
  resetLayoutStore()
  resetAttention()
})

describe("viewContext", () => {
  it("gives an empty stage for a project without a layout slice", () => {
    expect(viewContext(P)).toEqual({ stage: null, focused: null })
  })

  it("sends one pane for tabs sharing a group, focused at position 1", () => {
    seedTabs([net, rep2, run])
    const ctx = viewContext(P)
    expect(ctx.focused).toBe(1)
    expect(ctx.stage).toMatchObject({ type: "pane", active: 0 })
    expect(ctx.stage?.type === "pane" && ctx.stage.tabs.map((t) => t.kind)).toEqual([
      "network",
      "report",
      "run",
    ])
  })
})

describe("viewContext tab cap", () => {
  const many = (n: number, prefix: string): TabDescriptor[] =>
    Array.from({ length: n }, (_, i) => ({
      kind: "network",
      path: `${prefix}${i}.nc`,
      projectId: P,
    }))

  const panesOf = (ctx: ReturnType<typeof viewContext>) => {
    const out: { tabs: { id: string }[]; active: number }[] = []
    const walk = (n: NonNullable<typeof ctx.stage>): void => {
      if (n.type === "pane") out.push(n)
      else n.children.forEach((c) => walk(c.node))
    }
    if (ctx.stage) walk(ctx.stage)
    return out
  }

  it("sends at most 50 tabs, keeping each group's shown tab and a correct active index", () => {
    const left = many(40, "l")
    const right = many(30, "r")
    seedTabs(left)
    const store = useLayoutStore.getState()
    store.open(left[35])
    store.newGroup(refOf(left[35]), "right", store.projects[P].history.present.groups[0].id)
    for (const d of right) useLayoutStore.getState().open(d)
    const panes = panesOf(viewContext(P))
    expect(panes).toHaveLength(2)
    expect(panes.reduce((n, p) => n + p.tabs.length, 0)).toBeLessThanOrEqual(50)
    const live = useLayoutStore.getState().projects[P].history.present.groups
    panes.forEach((p, i) => {
      expect(p.tabs.length).toBeGreaterThan(0)
      const shown = live[i].tabs[live[i].active].ref
      const desc = descOf(shown, P)
      expect(desc?.kind === "network" && p.tabs[p.active].id).toBe(
        desc?.kind === "network" && desc.path,
      )
    })
  })
})

describe("viewContext groups", () => {
  it("sends an h split of one pane per group and the focused position", () => {
    seedTabs([net, rep1])
    const store = useLayoutStore.getState()
    store.newGroup(refOf(rep1), "right", store.projects[P].history.present.groups[0].id)
    const ctx = viewContext(P)
    expect(ctx.focused).toBe(2)
    expect(ctx.stage).toMatchObject({ type: "split", dir: "h" })
    expect(ctx.stage?.type === "split" && ctx.stage.children.map((c) => c.size)).toEqual([50, 50])
  })
})

describe("report order helpers", () => {
  it("lists report tabs in layout order and the focused report separately", () => {
    seedTabs([net, rep2, run])
    const store = useLayoutStore.getState()
    store.open(rep1)
    store.newGroup(refOf(rep1), "right", store.projects[P].history.present.groups[0].id)
    expect(openReportIds(P)).toEqual(["r2", "r1"])
    expect(focusedReportId(P)).toBe("r1")
  })
})

describe("viewContext section and item", () => {
  const tabsOf = (ctx: ReturnType<typeof viewContext>) =>
    ctx.stage?.type === "pane" ? ctx.stage.tabs : []

  it("sends the stored section and item of a network tab", () => {
    seedTabs([net])
    useLayoutStore.getState().setFields(refOf(net), { section: "results", item: "chart-1" })
    expect(tabsOf(viewContext(P))[0]).toMatchObject({ section: "results", item: "chart-1" })
  })

  it("sends the kind's default section when nothing is stored", () => {
    seedTabs([net])
    const [tab] = tabsOf(viewContext(P))
    expect(tab.section).toBe("results")
    expect(tab.item ?? null).toBeNull()
  })

  it("sends the section on screen for an untouched run tab", () => {
    seedTabs([run])
    const hide = show(tabKey(run), "execution")
    expect(tabsOf(viewContext(P))[0].section).toBe("execution")
    hide()
  })

  it("sends the section but no item on background tabs", () => {
    seedTabs([run, net])
    useLayoutStore.getState().setFields(refOf(net), { section: "map", item: "chart-1" })
    const ctx = viewContext(P)
    const active = ctx.stage?.type === "pane" ? ctx.stage.active : -1
    const background = tabsOf(ctx).filter((_, i) => i !== active)
    expect(background).toHaveLength(1)
    expect(background[0].section).toBe("map")
    expect(background[0].item ?? null).toBeNull()
  })

  it("sends a file tab with its path, section and item", () => {
    const file: TabDescriptor = { kind: "file", path: "data/a b.csv", projectId: P }
    seedTabs([file])
    useLayoutStore.getState().setFields(refOf(file), { item: "file-bars" })
    expect(tabsOf(viewContext(P))[0]).toMatchObject({
      kind: "file",
      id: "data/a b.csv",
      section: "figure",
      item: "file-bars",
    })
  })

  it("sends neither for a report", () => {
    seedTabs([rep1])
    const [tab] = tabsOf(viewContext(P))
    expect(tab.section ?? null).toBeNull()
    expect(tab.item ?? null).toBeNull()
  })
})
