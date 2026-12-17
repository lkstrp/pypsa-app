import { beforeEach, describe, expect, it } from "vitest"
import "../kinds"
import { useDialogStore } from "@/lib/stores/dialogs"
import { markDirty } from "../close"
import { isInUse, markInteraction } from "../stage/in-use"
import { PANE_TAB_CAP, reconcile, replayAdds, trimAssistantTabs, type Desired } from "./assistant"
import {
  listPanes,
  normalize,
  refKey,
  type Layout,
  type Node,
  type Pane,
  type SurfaceRef,
  type Tab,
} from "./model"
import { refOf, useLayoutStore } from "./store"

const ref = (id: string): SurfaceRef => ({ kind: "network", id })
const tab = (id: string, flags: Partial<Tab> = {}): Tab => ({
  ref: ref(id),
  pinned: false,
  byAssistant: false,
  ...flags,
})
const pane = (id: string, tabs: (string | Tab)[], active = 0): Pane => ({
  type: "pane",
  id,
  tabs: tabs.map((t) => (typeof t === "string" ? tab(t) : t)),
  active,
})
const row = (id: string, ...nodes: Node[]): Layout =>
  normalize({
    root: {
      type: "split",
      id,
      dir: "h",
      children: nodes.map((node) => ({ node, size: 1 })),
    },
  })
const one = (p: Pane): Layout => ({ root: p })
const ids = (p: Pane) => p.tabs.map((t) => t.ref.id)
const shown = (p: Pane) => p.tabs[p.active]?.ref.id
const idle = { inUse: () => false, lastPaneId: null }

function ok(r: ReturnType<typeof reconcile>): Layout {
  if (!("layout" in r)) throw new Error("expected a layout, got held")
  return r.layout
}

describe("reconcile", () => {
  it("applies a replace of an idle shown surface and keeps the old one as a background tab", () => {
    const present = one(pane("p1", [tab("a"), tab("b")]))
    const desired: Desired = { layout: one(pane("p1", ["c"])), continues: { p1: ref("a") } }
    const [p] = listPanes(ok(reconcile(present, desired, idle)))
    expect(shown(p)).toBe("c")
    expect(ids(p).sort()).toEqual(["a", "b", "c"])
  })

  it("holds the same replace while the shown surface is in use", () => {
    const present = one(pane("p1", ["a", "b"]))
    const desired: Desired = { layout: one(pane("p1", ["c"])), continues: { p1: ref("a") } }
    markInteraction("pr", "p1", 5_000)
    const guard = { inUse: (r: SurfaceRef) => isInUse("pr", r, present, 5_500), lastPaneId: null }
    expect(reconcile(present, desired, guard)).toEqual({ held: [ref("a")] })
  })

  it("holds a replace of a dirty surface at any age", () => {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    useLayoutStore.getState().setActiveProject("pr")
    const a = { kind: "network" as const, path: "a", projectId: "pr" }
    useLayoutStore.getState().open(a)
    markDirty(a)
    const present = one(pane("p1", [{ ...tab("a"), ref: refOf(a) }]))
    const desired: Desired = { layout: one(pane("p1", ["c"])), continues: { p1: refOf(a) } }
    const guard = { inUse: (r: SurfaceRef) => isInUse("pr", r, present, 1e12), lastPaneId: null }
    expect(reconcile(present, desired, guard)).toEqual({ held: [refOf(a)] })
  })

  it("lets an in-use surface stay shown while the rest changes", () => {
    const present = one(pane("p1", ["a", "b"]))
    const desired: Desired = {
      layout: row("s1", pane("p1", ["a", "b"]), pane("p2", ["c"])),
      continues: { p1: ref("a") },
    }
    const guard = { inUse: (r: SurfaceRef) => r.id === "a", lastPaneId: null }
    expect(listPanes(ok(reconcile(present, desired, guard)))).toHaveLength(2)
  })

  it("opens a replace aimed at a pinned tab beside it", () => {
    const present = one(pane("p1", [tab("a", { pinned: true }), tab("b")]))
    const desired: Desired = { layout: one(pane("p1", ["c"])), continues: { p1: ref("a") } }
    const layout = ok(reconcile(present, desired, idle))
    const [left, right] = listPanes(layout)
    expect(shown(left)).toBe("a")
    expect(left.tabs[0].pinned).toBe(true)
    expect(ids(left)).toContain("b")
    expect(ids(right)).toEqual(["c"])
    expect(layout.root).toMatchObject({ type: "split", dir: "h" })
  })

  it("gives a pinned tab whose pane vanished a new pane at the right of the root", () => {
    const present = row("s1", pane("p1", ["a"]), pane("p2", [tab("b", { pinned: true })]))
    const desired: Desired = { layout: one(pane("p1", ["c"])), continues: { p1: ref("a") } }
    const panes = listPanes(ok(reconcile(present, desired, idle)))
    expect(panes.map(shown)).toEqual(["c", "b"])
  })

  it("flags tabs new to the stage and keeps the flags of existing ones", () => {
    const present = one(pane("p1", [tab("a", { byAssistant: true, pinned: true }), tab("b")]))
    const desired: Desired = {
      layout: one(pane("p1", ["a", "b", "c"])),
      continues: { p1: ref("a") },
    }
    const [p] = listPanes(ok(reconcile(present, desired, idle)))
    const by = Object.fromEntries(p.tabs.map((t) => [t.ref.id, t]))
    expect(by.a).toMatchObject({ byAssistant: true, pinned: true })
    expect(by.b).toMatchObject({ byAssistant: false, pinned: false })
    expect(by.c).toMatchObject({ byAssistant: true, pinned: false })
  })

  it("falls back to background tabs of the last-used pane when a pane would pass four", () => {
    const present = row(
      "s1",
      pane("p1", [tab("a", { pinned: true })]),
      pane("p2", ["b"]),
      pane("p3", ["c"]),
      pane("p4", ["d"]),
    )
    const desired: Desired = {
      layout: row("s1", pane("p1", ["x"]), pane("p2", ["b"]), pane("p3", ["c"]), pane("p4", ["d"])),
      continues: { p1: ref("a"), p2: ref("b"), p3: ref("c"), p4: ref("d") },
    }
    const layout = ok(reconcile(present, desired, { inUse: () => false, lastPaneId: "p3" }))
    const panes = listPanes(layout)
    expect(panes.map(shown)).toEqual(["a", "b", "c", "d"])
    expect(ids(panes[2])).toEqual(["c", "x"])
    expect(panes[2].tabs[1].byAssistant).toBe(true)
  })

  it("trims the oldest clean unpinned assistant tab past the cap", () => {
    const present = one(
      pane(
        "p1",
        ["a", tab("b", { byAssistant: true }), tab("c", { byAssistant: true }), "d", "e"],
        0,
      ),
    )
    const desired: Desired = {
      layout: one(pane("p1", ["a", "b", "c", "d", "e", "f"])),
      continues: { p1: ref("a") },
    }
    const [p] = listPanes(ok(reconcile(present, desired, idle)))
    expect(ids(p)).toEqual(["a", "c", "d", "e", "f"])
  })
})

describe("trimAssistantTabs", () => {
  const by = (id: string, f: Partial<Tab> = {}) => tab(id, { byAssistant: true, ...f })

  it("spares pinned, dirty, shown and user tabs, closing the leftmost others", () => {
    const layout = one(
      pane(
        "p1",
        [by("a", { pinned: true }), by("b"), by("c"), tab("d"), by("e"), by("f"), by("g")],
        6,
      ),
    )
    const [p] = listPanes(trimAssistantTabs(layout, (r) => r.id === "b"))
    expect(ids(p)).toEqual(["a", "b", "d", "f", "g"])
    expect(p.tabs.length).toBe(PANE_TAB_CAP)
    expect(shown(p)).toBe("g")
  })

  it("leaves a pane with nothing trimmable over the cap", () => {
    const layout = one(pane("p1", ["a", "b", "c", "d", "e", "f"]))
    expect(listPanes(trimAssistantTabs(layout, () => false))[0].tabs).toHaveLength(6)
  })
})

describe("replayAdds", () => {
  const four = () =>
    row("s1", pane("p1", ["a"]), pane("p2", ["b", "b2"]), pane("p3", ["c"]), pane("p4", ["d"]))
  const idle = (lastPaneId: string | null = null) => ({ inUse: () => false, lastPaneId })
  const replayed = (...args: Parameters<typeof replayAdds>) => {
    const out = replayAdds(...args)
    if (!("layout" in out)) throw new Error("held")
    return out.layout
  }

  it("splits beside the anchor pane below four panes, flagged", () => {
    const present = row("s1", pane("p1", ["a"]), pane("p2", ["b"]))
    const out = replayed(present, [{ surface: ref("x"), edge: "bottom", anchor: ref("a") }], idle())
    const panes = listPanes(out)
    expect(panes).toHaveLength(3)
    const x = panes.find((p) => ids(p).includes("x"))!
    expect(x.tabs[0].byAssistant).toBe(true)
    expect(out.root).toMatchObject({ type: "split", dir: "h" })
    expect(JSON.stringify(out)).toContain('"dir":"v"')
  })

  it("adds a background tab to the anchor pane at four panes", () => {
    const out = replayed(four(), [{ surface: ref("x"), edge: "right", anchor: ref("b") }], idle())
    const panes = listPanes(out)
    expect(panes).toHaveLength(4)
    expect(ids(panes[1])).toEqual(["b", "b2", "x"])
    expect(shown(panes[1])).toBe("b")
    expect(panes[1].tabs[2].byAssistant).toBe(true)
  })

  it("uses the last-used pane without an anchor and activates a surface already there", () => {
    const out = replayed(
      four(),
      [
        { surface: ref("x"), edge: "right", anchor: null },
        { surface: ref("b2"), edge: "right", anchor: null },
      ],
      idle("p3"),
    )
    const panes = listPanes(out)
    expect(ids(panes[2])).toEqual(["c", "x"])
    expect(shown(panes[1])).toBe("b2")
  })

  it("closes the oldest assistant tab when a background add passes the cap", () => {
    const flagged = (id: string) => tab(id, { byAssistant: true })
    const full = row(
      "s1",
      pane("p1", ["a", flagged("e1"), flagged("e2"), flagged("e3"), flagged("e4")]),
      pane("p2", ["b"]),
      pane("p3", ["c"]),
      pane("p4", ["d"]),
    )
    const out = replayed(full, [{ surface: ref("x"), edge: "right", anchor: ref("a") }], idle())
    expect(ids(listPanes(out)[0])).toEqual(["a", "e2", "e3", "e4", "x"])
  })

  it("opens the surface as the only pane of an empty stage", () => {
    const out = replayed(
      one(pane("p1", [])),
      [{ surface: ref("x"), edge: "right", anchor: null }],
      idle(),
    )
    expect(listPanes(out).map(ids)).toEqual([["x"]])
  })

  it("opens a background tab beside its pane, leaving the pinned tab shown", () => {
    const present = one(pane("p1", [tab("r", { pinned: true }), tab("n")]))
    const out = replayed(present, [{ surface: ref("n"), edge: "right", anchor: ref("r") }], {
      inUse: (r) => r.id === "r",
      lastPaneId: null,
    })
    const panes = listPanes(out)
    expect(panes.map(ids)).toEqual([["r"], ["n"]])
    expect(panes[0].tabs[0].pinned).toBe(true)
  })

  it("moves a surface shown in another pane beside the anchor", () => {
    const present = row("s1", pane("p1", ["a"]), pane("p2", ["b", "b2"], 1))
    const out = replayed(
      present,
      [{ surface: ref("b2"), edge: "bottom", anchor: ref("a") }],
      idle(),
    )
    expect(listPanes(out).map(ids)).toEqual([["a"], ["b2"], ["b"]])
  })

  it("holds moving a shown surface in use out of its pane", () => {
    const present = row("s1", pane("p1", ["a"]), pane("p2", ["b", "b2"], 1))
    const out = replayAdds(present, [{ surface: ref("b2"), edge: "right", anchor: ref("a") }], {
      inUse: (r) => r.id === "b2",
      lastPaneId: null,
    })
    expect(out).toEqual({ held: [ref("b2")] })
  })

  it("holds an add that would bring a tab forward over a surface in use", () => {
    const out = replayAdds(four(), [{ surface: ref("b2"), edge: "right", anchor: null }], {
      inUse: (r) => r.id === "b",
      lastPaneId: null,
    })
    expect(out).toEqual({ held: [ref("b")] })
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
    const [p] = listPanes(before)
    s().applyAssistant({
      root: { ...p, tabs: [...p.tabs, tab("x", { byAssistant: true })], active: 2 },
    })
    expect(shown(listPanes(present())[0])).toBe("x")
    expect(s().projects[P].history.past.at(-1)).toEqual(before)
    s().undo()
    expect(present()).toEqual(before)
    expect(shown(listPanes(present())[0])).toBe("a")
  })

  it("does not open the discard dialog when it drops a dirty tab", () => {
    markDirty(d("a"))
    s().applyAssistant(one(pane("p1", ["x"])))
    expect(useDialogStore.getState().open).toBeNull()
    expect(listPanes(present())[0].tabs.map((t) => refKey(t.ref))).toEqual(["network:x"])
  })
})
