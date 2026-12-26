import { describe, expect, it } from "vitest"
import "../kinds"
import { useDialogStore } from "@/lib/stores/dialogs"
import { markDirty } from "../close"
import {
  GROUP_TAB_CAP,
  applyAdds,
  revertTurn,
  trimAssistantTabs,
  type Adds,
  type TurnLedger,
} from "./assistant"
import { normalize, type Group, type Layout, type SurfaceRef, type Tab } from "./model"
import { useLayoutStore } from "./store"

const ref = (id: string): SurfaceRef => ({ kind: "network", id })
const tab = (id: string, flags: Partial<Tab> = {}): Tab => ({
  ref: ref(id),
  pinned: false,
  byAssistant: false,
  ...flags,
})
const group = (size: number, tabs: (string | Tab)[], active = 0): Group => ({
  id: "",
  size,
  tabs: tabs.map((t) => (typeof t === "string" ? tab(t) : t)),
  active,
})
const row = (...groups: Group[]): Layout => normalize({ groups })
const only = (tabs: (string | Tab)[], active = 0): Layout => row(group(100, tabs, active))
const ids = (g: Group) => g.tabs.map((t) => t.ref.id)
const shown = (g: Group) => g.tabs[g.active]?.ref.id
const idle = { isDirty: () => false }
const add = (
  id: string,
  slot: "main" | "side" = "main",
  anchor: string | null = null,
): Adds[0] => ({
  surface: ref(id),
  slot,
  anchor: anchor ? ref(anchor) : null,
})

describe("trimAssistantTabs", () => {
  const by = (id: string, f: Partial<Tab> = {}) => tab(id, { byAssistant: true, ...f })

  it("spares pinned, dirty, shown and user tabs, closing the leftmost others", () => {
    const layout = only(
      [by("a", { pinned: true }), by("b"), by("c"), tab("d"), by("e"), by("f"), by("g")],
      6,
    )
    const [g] = trimAssistantTabs(layout, (r) => r.id === "b").groups
    expect(ids(g)).toEqual(["a", "b", "d", "f", "g"])
    expect(g.tabs.length).toBe(GROUP_TAB_CAP)
    expect(shown(g)).toBe("g")
  })

  it("leaves a group with nothing trimmable over the cap", () => {
    const layout = only(["a", "b", "c", "d", "e", "f"])
    expect(trimAssistantTabs(layout, () => false).groups[0].tabs).toHaveLength(6)
  })
})

describe("applyAdds", () => {
  it("opens a main add in the widest non-pinned group, shown, flagged, and focuses it", () => {
    const present = row(group(30, [tab("p", { pinned: true })]), group(20, ["a"]), group(50, ["b"]))
    const out = applyAdds(present, [add("x")], idle)
    const g = out.layout.groups[2]
    expect(ids(g)).toEqual(["b", "x"])
    expect(shown(g)).toBe("x")
    expect(g.tabs[1].byAssistant).toBe(true)
    expect(out.focusGroupId).toBe(g.id)
  })

  it("puts a side add in the existing second group", () => {
    const present = row(group(70, ["a"]), group(30, ["b"]))
    const out = applyAdds(present, [add("x", "side")], idle)
    expect(ids(out.layout.groups[1])).toEqual(["b", "x"])
    expect(out.focusGroupId).toBe("g2")
  })

  it("puts a side add in main when there is one group", () => {
    const out = applyAdds(row(group(100, ["a"])), [add("x", "side")], idle)
    expect(out.layout.groups).toHaveLength(1)
    expect(ids(out.layout.groups[0])).toEqual(["a", "x"])
  })

  it("prefers the group holding the anchor", () => {
    const present = row(group(70, ["a"]), group(30, ["b"]))
    const out = applyAdds(present, [add("x", "main", "b")], idle)
    expect(ids(out.layout.groups[1])).toEqual(["b", "x"])
  })

  it("never raises the group count past what was there", () => {
    const present = row(group(34, ["a"]), group(33, ["b"]), group(33, ["c"]))
    const out = applyAdds(present, [add("x"), add("y", "side"), add("z", "side")], idle)
    expect(out.layout.groups).toHaveLength(3)
  })

  it("opens the first group of an empty stage", () => {
    const out = applyAdds({ groups: [] }, [add("x"), add("y", "side")], idle)
    expect(out.layout.groups).toHaveLength(1)
    expect(ids(out.layout.groups[0])).toEqual(["x", "y"])
    expect(out.focusGroupId).toBe("g1")
  })

  it("activates a surface already on the stage in place, even pinned", () => {
    const present = row(group(50, [tab("a", { pinned: true }), "c"], 1), group(50, ["b"]))
    const out = applyAdds(present, [add("a", "side")], idle)
    expect(out.layout.groups.map(ids)).toEqual([["a", "c"], ["b"]])
    expect(shown(out.layout.groups[0])).toBe("a")
    expect(out.focusGroupId).toBe("g1")
  })

  it("focuses the group main lands in, past a pinned group", () => {
    const present = row(group(20, [tab("p", { pinned: true })]), group(80, ["a"]))
    expect(applyAdds(present, [add("x")], idle).focusGroupId).toBe("g2")
  })

  it("trims the oldest unpinned assistant tab when a group passes 5", () => {
    const by = (id: string) => tab(id, { byAssistant: true })
    const present = row(group(100, [tab("a"), by("b"), by("c"), by("d"), by("e")]))
    const out = applyAdds(present, [add("f")], idle)
    expect(ids(out.layout.groups[0])).toEqual(["a", "c", "d", "e", "f"])
  })
})

describe("revertTurn", () => {
  const ledger = (part: Partial<TurnLedger> = {}): TurnLedger => ({
    applied: 1,
    opened: [],
    closed: [],
    activeBefore: [],
    shownAfter: [],
    sections: [],
    ...part,
  })

  it("closes what the turn opened and reopens what it closed", () => {
    const present = row(group(60, ["a", tab("x", { byAssistant: true })], 1), group(40, ["b"]))
    const out = revertTurn(
      present,
      ledger({
        opened: [{ ref: ref("x"), group: 0, mates: [ref("a")], others: [ref("b")] }],
        closed: [{ ref: ref("old"), group: 1, mates: [ref("b")], others: [ref("a")] }],
      }),
    )
    expect(ids(out.groups[0])).toEqual(["a"])
    expect(ids(out.groups[1])).toEqual(["b", "old"])
    expect(out.groups[1].tabs[1].byAssistant).toBe(true)
  })

  it("reopens a closed tab in main when its group is gone", () => {
    const out = revertTurn(
      row(group(100, ["a"])),
      ledger({ closed: [{ ref: ref("old"), group: 3, mates: [], others: [ref("a")] }] }),
    )
    expect(ids(out.groups[0])).toEqual(["a", "old"])
  })

  it("keeps a tab the user moved or opened during the turn", () => {
    const present = row(
      group(50, ["a", tab("mine", { byAssistant: true })]),
      group(50, [tab("moved", { byAssistant: true }), "b"]),
    )
    const out = revertTurn(
      present,
      ledger({
        opened: [
          { ref: ref("moved"), group: 0, mates: [ref("a")], others: [ref("b")] },
          { ref: ref("gone"), group: 0, mates: [ref("a")], others: [ref("b")] },
        ],
      }),
    )
    expect(ids(out.groups[0])).toEqual(["a", "mine"])
    expect(ids(out.groups[1])).toEqual(["moved", "b"])
  })

  it("closes a turn's tab whose group shifted left when the user closed a group before it", () => {
    // The turn put x into the side group, then the user closed the only tab of the first one.
    const present = row(group(100, ["b", tab("x", { byAssistant: true })], 1))
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 1, mates: [ref("b")], others: [ref("a")] }] }),
    )
    expect(out.groups.map(ids)).toEqual([["b"]])
  })

  it("closes a turn's lone tab whose group shifted left", () => {
    const present = row(group(100, [tab("x", { byAssistant: true })]))
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 1, mates: [], others: [ref("a")] }] }),
    )
    expect(out.groups).toEqual([])
  })

  it("keeps a turn's tab the user moved into another group", () => {
    const present = row(group(50, ["a", tab("x", { byAssistant: true })]), group(50, ["b"]))
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 1, mates: [ref("b")], others: [ref("a")] }] }),
    )
    expect(ids(out.groups[0])).toEqual(["a", "x"])
  })

  it("closes a turn's tab beside its mate after the user dragged another tab into its group", () => {
    const present = row(group(50, ["a", tab("x", { byAssistant: true }), "y"]), group(50, ["b"]))
    const out = revertTurn(
      present,
      ledger({
        opened: [{ ref: ref("x"), group: 0, mates: [ref("a")], others: [ref("b"), ref("y")] }],
      }),
    )
    expect(out.groups.map(ids)).toEqual([["a", "y"], ["b"]])
  })

  it("closes a turn's tab after the user moved its group mate away", () => {
    const present = row(group(50, [tab("x", { byAssistant: true })]), group(50, ["b", "a"]))
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 0, mates: [ref("a")], others: [ref("b")] }] }),
    )
    expect(out.groups.map(ids)).toEqual([["b", "a"]])
  })

  it("keeps a turn's tab that left its mates alone for a group of its own", () => {
    const present = row(
      group(30, ["a"]),
      group(40, [tab("x", { byAssistant: true })]),
      group(30, ["b"]),
    )
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 0, mates: [ref("a")], others: [ref("b")] }] }),
    )
    expect(out.groups.map(ids)).toEqual([["a"], ["x"], ["b"]])
  })

  it("reopens a closed tab beside its old group mates after the groups shifted", () => {
    const present = row(group(50, ["b"]), group(50, ["c"]))
    const out = revertTurn(
      present,
      ledger({
        closed: [{ ref: ref("old"), group: 1, mates: [ref("b")], others: [ref("a"), ref("c")] }],
      }),
    )
    expect(out.groups.map(ids)).toEqual([["b", "old"], ["c"]])
  })

  it("restores the active tabs that are still on the stage", () => {
    const present = row(group(50, ["a", "b", tab("x", { byAssistant: true })], 2), group(50, ["c"]))
    const out = revertTurn(
      present,
      ledger({
        opened: [{ ref: ref("x"), group: 0, mates: [ref("a"), ref("b")], others: [ref("c")] }],
        activeBefore: [ref("a"), ref("zzz")],
      }),
    )
    expect(shown(out.groups[0])).toBe("a")
  })

  it("re-shows the tab from before a turn that only switched to an open tab", () => {
    const present = row(group(100, ["a", "b"], 1))
    const out = revertTurn(present, ledger({ activeBefore: [ref("a")], shownAfter: [ref("b")] }))
    expect(ids(out.groups[0])).toEqual(["a", "b"])
    expect(shown(out.groups[0])).toBe("a")
  })

  it("leaves the tab the user picked after the turn shown", () => {
    // The turn opened x over a, then the user clicked u.
    const present = row(group(100, ["a", "u", tab("x", { byAssistant: true })], 1))
    const out = revertTurn(
      present,
      ledger({
        opened: [{ ref: ref("x"), group: 0, mates: [ref("a"), ref("u")], others: [] }],
        activeBefore: [ref("a")],
      }),
    )
    expect(ids(out.groups[0])).toEqual(["a", "u"])
    expect(shown(out.groups[0])).toBe("u")
  })

  it("leaves an agent tab the user pinned", () => {
    const present = row(group(100, ["a", tab("x", { byAssistant: true, pinned: true })]))
    const out = revertTurn(
      present,
      ledger({ opened: [{ ref: ref("x"), group: 0, mates: [ref("a")], others: [] }] }),
    )
    expect(ids(out.groups[0])).toEqual(["a", "x"])
  })
})

describe("a layout the assistant applies", () => {
  it("does not open the discard dialog when it drops a dirty tab", () => {
    const P = "pa"
    const present = () => useLayoutStore.getState().projects[P].history.present
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    useLayoutStore.getState().setActiveProject(P)
    const dropped = { kind: "network" as const, path: "a", projectId: P }
    useLayoutStore.getState().open(dropped)
    markDirty(dropped)
    const turn = { sessionId: "s", messageId: "m" }
    useLayoutStore.getState().applyAssistant(P, only(["x"]), turn)
    expect(useDialogStore.getState().open).toBeNull()
    expect(ids(present().groups[0])).toEqual(["x"])
  })
})
