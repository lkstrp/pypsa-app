/** "Show in tables" from a map tab: the owning network's tab opens on the table row. */
import { beforeEach, describe, expect, it } from "vitest"
import { useTabStore } from "@/workspace"
import { showInTables } from "./show-in-tables"

beforeEach(() => useTabStore.setState(useTabStore.getInitialState()))

const focusedEntry = () => {
  const slice = useTabStore.getState().projects.p1
  const group = slice.groups.find((g) => g.id === slice.focusedGroupId)!
  return group.entries.find((e) => e.key === group.activeKey)!
}

describe("showInTables", () => {
  it("opens the network's tab and sets the tables fields on it", () => {
    useTabStore.setState({ activeProjectId: "p1" })
    showInTables("p1", "n1.nc", "Bus", "A")
    expect(focusedEntry().desc).toEqual({ kind: "network", path: "n1.nc", projectId: "p1" })
    expect(focusedEntry().state.fields).toEqual({ section: "tables", component: "Bus", row: "A" })
  })
})
