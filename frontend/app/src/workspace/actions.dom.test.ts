import { afterEach, beforeEach, describe, expect, it } from "vitest"
import type { TabDescriptor } from "./kinds"
import { focusedGroup, refOf, useLayoutStore } from "./layout/store"
import { refKey } from "./layout/model"
import { itemDesc, resetLayoutStore } from "./layout/test-support"
import { openItemTab, openTab } from "./actions"
import { hasRoomBeside } from "./window-fit"

const A: TabDescriptor = { kind: "network", path: "a", projectId: "p1" }
const B: TabDescriptor = { kind: "network", path: "b", projectId: "p1" }

const activeKey = () => {
  const g = focusedGroup(useLayoutStore.getState())!
  return refKey(g.tabs[g.active].ref)
}

beforeEach(() => {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("p1")
})

describe("openItemTab", () => {
  const item = itemDesc("c1", "p1")
  const groups = () =>
    useLayoutStore
      .getState()
      .projects.p1.history.present.groups.map((g) => g.tabs.map((t) => refKey(t.ref)))
  const keys = (...rows: TabDescriptor[][]) => rows.map((r) => r.map((d) => refKey(refOf(d))))
  const width = window.innerWidth
  const resize = (px: number) => Object.assign(window, { innerWidth: px })

  beforeEach(() => resize(1440))
  afterEach(() => resize(width))

  it.each([
    [1200, false],
    [1440, true],
  ])("counts the first group of an empty stage at %ipx", (px, room) => {
    resize(px)
    expect(hasRoomBeside()).toBe(room)
  })

  it("opens in a new focused group on the right when there is room", () => {
    openTab(A)
    openItemTab(item)
    expect(groups()).toEqual(keys([A], [item]))
    expect(activeKey()).toBe(refKey(refOf(item)))
  })

  it.each([
    ["a narrow window", () => resize(1200)],
    ["a phone", () => resize(400)],
    ["a chat-only window", () => useLayoutStore.getState().setChatOnly(true)],
    ["the group cap", () => useLayoutStore.getState().setMaxGroups(1)],
  ])("uses the focused group in %s", (_name, arrange) => {
    openTab(A)
    arrange()
    openItemTab(item)
    expect(groups()).toEqual(keys([A, item]))
  })

  it("uses the other group and focuses the tab there", () => {
    openTab(A)
    openTab(B)
    useLayoutStore.getState().newGroup(refOf(B), "right", "g1")
    useLayoutStore.getState().activate(refOf(A))
    openItemTab(item)
    expect(groups()).toEqual(keys([A], [B, item]))
    expect(activeKey()).toBe(refKey(refOf(item)))
  })

  it("activates an open item where it is", () => {
    openTab(item)
    openTab(A)
    openItemTab(item)
    expect(groups()).toEqual(keys([item, A]))
    expect(activeKey()).toBe(refKey(refOf(item)))
  })

  it("gives an empty stage its first group", () => {
    openItemTab(item)
    expect(groups()).toEqual(keys([item]))
  })
})
