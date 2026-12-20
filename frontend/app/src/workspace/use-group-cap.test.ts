import { renderHook } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { act } from "react"
import { useLayoutStore } from "@/workspace"
import { seedTabs } from "./layout/test-support"
import { useGroupCap } from "./use-group-cap"

function stubMedia(matches: boolean) {
  let on: (() => void) | undefined
  const mql = {
    matches,
    addEventListener: (_: string, fn: () => void) => (on = fn),
    removeEventListener: () => {},
  }
  vi.stubGlobal("matchMedia", () => mql)
  return (next: boolean) => {
    mql.matches = next
    on?.()
  }
}

afterEach(() => vi.unstubAllGlobals())

describe("useGroupCap", () => {
  it("allows 3 groups from 1440 px up", () => {
    stubMedia(true)
    renderHook(() => useGroupCap())
    expect(useLayoutStore.getState().frame.maxGroups).toBe(3)
  })

  it("folds 3 groups to 2 when the width drops below 1440 px", () => {
    const set = stubMedia(true)
    seedTabs([
      { kind: "report", reportId: "r1", projectId: "p1" },
      { kind: "report", reportId: "r2", projectId: "p1" },
      { kind: "report", reportId: "r3", projectId: "p1" },
    ])
    const s = useLayoutStore.getState()
    s.newGroup({ kind: "report", id: "r2" }, "right", null)
    s.newGroup({ kind: "report", id: "r3" }, "right", null)
    renderHook(() => useGroupCap())
    expect(useLayoutStore.getState().projects.p1.history.present.groups).toHaveLength(3)
    act(() => set(false))
    expect(useLayoutStore.getState().frame.maxGroups).toBe(2)
    expect(useLayoutStore.getState().projects.p1.history.present.groups).toHaveLength(2)
  })
})
