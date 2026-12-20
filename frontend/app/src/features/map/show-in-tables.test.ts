/** "Show in tables" from a map tab: the owning network's tab opens on the table row. */
import { beforeEach, describe, expect, it } from "vitest"
import { refOf, useLayoutStore } from "@/workspace"
import { refKey } from "@/workspace/layout/model"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import { showInTables } from "./show-in-tables"

beforeEach(resetLayoutStore)

describe("showInTables", () => {
  it("opens the network's tab and sets the tables fields on it", () => {
    const desc = { kind: "network", path: "n1.nc", projectId: "p1" } as const
    useLayoutStore.getState().setActiveProject("p1")
    showInTables("p1", "n1.nc", "Bus", "A")
    const slice = useLayoutStore.getState().projects.p1
    expect(slice.viewState[refKey(refOf(desc))].fields).toEqual({
      section: "tables",
      component: "Bus",
      row: "A",
    })
    expect(slice.history.present.groups).toMatchObject([{ tabs: [{ ref: refOf(desc) }] }])
  })
})
