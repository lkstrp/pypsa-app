import { fireEvent, render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { useLayoutStore } from "@/workspace"
import { seedTabs } from "./layout/test-support"
import { useGroupKeys } from "./use-group-keys"

const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({ useIsMobile: () => mobile.value }))

function Host() {
  useGroupKeys()
  return <textarea data-testid="ta" />
}

const mod = isMac ? { metaKey: true } : { ctrlKey: true }
const groups = () =>
  useLayoutStore
    .getState()
    .projects.p1.history.present.groups.map((g) => g.tabs.map((t) => `${t.ref.kind}:${t.ref.id}`))
const report = (reportId: string) => ({ kind: "report" as const, reportId, projectId: "p1" })

describe("useGroupKeys", () => {
  beforeEach(() => {
    mobile.value = false
  })

  it("moves the active tab of a group with two tabs into a group on its right", () => {
    seedTabs([report("r1"), report("r2")])
    render(<Host />)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toEqual([["report:r2"], ["report:r1"]])
  })

  it("opens Project on the left for a single tab", () => {
    seedTabs([report("r1")])
    render(<Host />)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toEqual([["library:"], ["report:r1"]])
  })

  it("opens Project about 300 px wide", () => {
    seedTabs([report("r1")])
    useLayoutStore.getState().setStageWidth(1200)
    render(<Host />)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    const sizes = useLayoutStore.getState().projects.p1.history.present.groups.map((g) => g.size)
    expect(sizes).toEqual([25, 75])
  })

  it("shows Project where it is when it is already open", () => {
    seedTabs([report("r1")])
    useLayoutStore.getState().newGroup({ kind: "library", id: "" }, "left", null, {
      kind: "library",
      projectId: "p1",
    })
    useLayoutStore.getState().focusGroup("g2")
    render(<Host />)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toEqual([["library:"], ["report:r1"]])
    expect(useLayoutStore.getState().projects.p1.focusedGroupId).toBe("g1")
  })

  it("does nothing at the cap", () => {
    seedTabs([report("r1"), report("r2"), report("r3"), report("r4")])
    const s = useLayoutStore.getState()
    s.newGroup({ kind: "report", id: "r2" }, "right", null)
    s.newGroup({ kind: "report", id: "r3" }, "right", null)
    s.focusGroup("g1")
    render(<Host />)
    const before = groups()
    expect(before).toHaveLength(3)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toEqual(before)
  })

  it("ignores the key in a text field and below md", () => {
    seedTabs([report("r1"), report("r2")])
    const { getByTestId, rerender } = render(<Host />)
    fireEvent.keyDown(getByTestId("ta"), { key: "\\", ...mod })
    expect(groups()).toHaveLength(1)
    mobile.value = true
    rerender(<Host />)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toHaveLength(1)
  })
})
