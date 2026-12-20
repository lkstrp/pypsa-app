import { afterEach, describe, expect, it } from "vitest"
import type { TabDescriptor } from "./kinds"
import { descOf, refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore, seedTabs } from "./layout/test-support"
import { focusedReportId } from "./assistant-layout/wire"
import { openReportIds, viewContext } from "./view-context"

const P = "p1"
const net: TabDescriptor = { kind: "network", path: "a.nc", projectId: P }
const rep1: TabDescriptor = { kind: "report", reportId: "r1", projectId: P }
const rep2: TabDescriptor = { kind: "report", reportId: "r2", projectId: P }
const run: TabDescriptor = { kind: "run", runId: "u1", projectId: P }

afterEach(resetLayoutStore)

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
