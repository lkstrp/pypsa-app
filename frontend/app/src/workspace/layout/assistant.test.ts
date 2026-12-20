import { beforeEach, describe, expect, it } from "vitest"
import "../kinds"
import { useDialogStore } from "@/lib/stores/dialogs"
import { markDirty } from "../close"
import { GROUP_TAB_CAP, trimAssistantTabs } from "./assistant"
import { normalize, refKey, type Group, type Layout, type SurfaceRef, type Tab } from "./model"
import { refOf, useLayoutStore } from "./store"

const ref = (id: string): SurfaceRef => ({ kind: "network", id })
const tab = (id: string, flags: Partial<Tab> = {}): Tab => ({
  ref: ref(id),
  pinned: false,
  byAssistant: false,
  ...flags,
})
const one = (tabs: (string | Tab)[], active = 0): Layout =>
  normalize({
    groups: [
      {
        id: "",
        size: 100,
        tabs: tabs.map((t) => (typeof t === "string" ? tab(t) : t)),
        active,
      },
    ],
  })
const ids = (g: Group) => g.tabs.map((t) => t.ref.id)
const shown = (g: Group) => g.tabs[g.active]?.ref.id

describe("trimAssistantTabs", () => {
  const by = (id: string, f: Partial<Tab> = {}) => tab(id, { byAssistant: true, ...f })

  it("spares pinned, dirty, shown and user tabs, closing the leftmost others", () => {
    const layout = one(
      [by("a", { pinned: true }), by("b"), by("c"), tab("d"), by("e"), by("f"), by("g")],
      6,
    )
    const [g] = trimAssistantTabs(layout, (r) => r.id === "b").groups
    expect(ids(g)).toEqual(["a", "b", "d", "f", "g"])
    expect(g.tabs.length).toBe(GROUP_TAB_CAP)
    expect(shown(g)).toBe("g")
  })

  it("leaves a group with nothing trimmable over the cap", () => {
    const layout = one(["a", "b", "c", "d", "e", "f"])
    expect(trimAssistantTabs(layout, () => false).groups[0].tabs).toHaveLength(6)
  })
})

describe("applyAssistant", () => {
  const P = "pa"
  const d = (path: string) => ({ kind: "network" as const, path, projectId: P })
  const s = () => useLayoutStore.getState()
  const present = () => s().projects[P].history.present

  beforeEach(() => {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    s().setActiveProject(P)
    s().open(d("a"))
    s().open(d("b"))
  })

  it("is one undo step, focus included, and undo restores the previous layout", () => {
    s().activate(refOf(d("a")))
    const before = present()
    const [p] = before.groups
    s().applyAssistant({
      groups: [{ ...p, tabs: [...p.tabs, tab("x", { byAssistant: true })], active: 2 }],
    })
    expect(shown(present().groups[0])).toBe("x")
    expect(s().projects[P].history.past.at(-1)).toEqual(before)
    s().undo()
    expect(present()).toEqual(before)
    expect(shown(present().groups[0])).toBe("a")
  })

  it("does not open the discard dialog when it drops a dirty tab", () => {
    markDirty(d("a"))
    s().applyAssistant(one(["x"]))
    expect(useDialogStore.getState().open).toBeNull()
    expect(present().groups[0].tabs.map((t) => refKey(t.ref))).toEqual(["network:x"])
  })
})
