import { beforeEach, describe, expect, it } from "vitest"
import type { TabDescriptor } from "./kinds"
import { focusedGroup, refOf, useLayoutStore } from "./layout/store"
import { refKey } from "./layout/model"
import { resetLayoutStore, stageKeys } from "./layout/test-support"
import { closeFocusedTab, openTab, switchTab } from "./actions"
import { finishRename, useRenameStore } from "./rename"

const A: TabDescriptor = { kind: "network", path: "a", projectId: "p1" }
const B: TabDescriptor = { kind: "network", path: "b", projectId: "p1" }
const C: TabDescriptor = { kind: "network", path: "c", projectId: "p1" }

const activeKey = () => {
  const g = focusedGroup(useLayoutStore.getState())!
  return refKey(g.tabs[g.active].ref)
}

beforeEach(() => {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("p1")
})

describe("switchTab", () => {
  it("steps through the focused group's tabs and wraps at both ends", () => {
    for (const d of [A, B, C]) openTab(d)
    expect(activeKey()).toBe(refKey(refOf(C)))
    switchTab(1)
    expect(activeKey()).toBe(refKey(refOf(A)))
    switchTab(-1)
    expect(activeKey()).toBe(refKey(refOf(C)))
    switchTab(-1)
    expect(activeKey()).toBe(refKey(refOf(B)))
  })

  it("does nothing with one tab or none", () => {
    switchTab(1)
    openTab(A)
    switchTab(1)
    expect(activeKey()).toBe(refKey(refOf(A)))
  })
})

describe("closeFocusedTab", () => {
  it("closes the focused group's active tab", () => {
    openTab(A)
    openTab(B)
    closeFocusedTab()
    expect(stageKeys()).toEqual([refKey(refOf(A))])
  })

  it("does nothing on an empty stage", () => {
    closeFocusedTab()
    expect(stageKeys()).toEqual([])
  })
})

describe("finishRename", () => {
  it("closes the input and applies the trimmed name unless it is cancelled, empty or unchanged", () => {
    const applied: string[] = []
    const typed = (value: string | null) => {
      useRenameStore.getState().startRename({ kind: "map", key: "m1", where: "tab" })
      expect(useRenameStore.getState().renaming).toEqual({ kind: "map", key: "m1", where: "tab" })
      finishRename(value, "Plan", (name) => applied.push(name))
      expect(useRenameStore.getState().renaming).toBeNull()
    }
    for (const value of [null, "  ", "Plan", " Plan "]) typed(value)
    expect(applied).toEqual([])
    typed(" Grid ")
    expect(applied).toEqual(["Grid"])
  })
})
