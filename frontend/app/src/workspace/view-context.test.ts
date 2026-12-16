import { afterEach, describe, expect, it } from "vitest"
import type { TabDescriptor } from "./kinds"
import { listPanes } from "./layout/model"
import { refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore, seedTabs } from "./layout/test-support"
import { viewContext } from "./view-context"

const P = "p1"
const net: TabDescriptor = { kind: "network", path: "a.nc", projectId: P }
const rep1: TabDescriptor = { kind: "report", reportId: "r1", projectId: P }
const rep2: TabDescriptor = { kind: "report", reportId: "r2", projectId: P }
const run: TabDescriptor = { kind: "run", runId: "u1", projectId: P }

afterEach(resetLayoutStore)

describe("viewContext", () => {
  it("is empty for a project without tabs", () => {
    expect(viewContext(P)).toEqual({ focused: null, open: [] })
  })

  it("caps the open list at the 50 the API accepts", () => {
    const many: TabDescriptor[] = Array.from({ length: 60 }, (_, i) => ({
      kind: "report",
      reportId: `x${i}`,
      projectId: P,
    }))
    seedTabs(many)
    const ctx = viewContext(P)
    expect(ctx.focused).toEqual({ kind: "report", id: "x0" })
    expect(ctx.open).toHaveLength(50)
  })

  it("lists the focused active tab, then the rest pane by pane in tab order", () => {
    seedTabs([net, rep2, run])
    const store = useLayoutStore.getState()
    // rep1 opens in a second pane, which becomes the one last interacted with.
    store.open(rep1)
    store.split(refOf(rep1), listPanes(store.projects[P].history.present)[0].id, "right")
    expect(viewContext(P)).toEqual({
      focused: { kind: "report", id: "r1" },
      open: [
        { kind: "network", id: "a.nc" },
        { kind: "report", id: "r2" },
        { kind: "run", id: "u1" },
      ],
    })
  })
})
