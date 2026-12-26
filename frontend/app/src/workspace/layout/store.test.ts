import { beforeEach, describe, expect, it } from "vitest"
import "../kinds"
import * as H from "./history"
import type { TabDescriptor } from "../kinds"
import { refKey, type Layout, type SurfaceRef } from "./model"
import { DEFAULT_FRAME, parseFrame } from "./persistence"
import {
  LAYOUT_STORAGE_KEY,
  LEGACY_STORAGE_KEY,
  canRedo,
  canUndo,
  focusedGroup,
  focusedRef,
  inspectorOpen,
  isStageEmpty,
  parseStored,
  refOf,
  useLayoutStore,
} from "./store"

const P = "p1"
const net = (path: string): TabDescriptor => ({
  kind: "network",
  path,
  projectId: P,
})
const run = (runId: string): TabDescriptor => ({
  kind: "run",
  runId,
  projectId: P,
})
const A = net("a")
const B = net("b")
const C = run("c")

const s = () => useLayoutStore.getState()
const slice = () => s().projects[P]
const layout = () => slice().history.present
const groups = () => layout().groups
const keys = (i: number) => groups()[i].tabs.map((t) => refKey(t.ref))
const steps = () => slice().history.past.length
const focusedId = () => slice().focusedGroupId
const groupOf = (d: TabDescriptor) =>
  groups().find((g) => g.tabs.some((t) => refKey(t.ref) === refKey(refOf(d))))!

const tab = (d: TabDescriptor, extra = {}) => ({
  ref: refOf(d),
  pinned: false,
  byAssistant: false,
  ...extra,
})
const groupsLayout = (...cols: TabDescriptor[][]): Layout => ({
  groups: cols.map((c, i) => ({
    id: `x${i}`,
    tabs: c.map((d) => tab(d)),
    active: 0,
    size: Math.floor(100 / cols.length) + (i === 0 ? 100 % cols.length : 0),
  })),
})

beforeEach(() => {
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  s().setActiveProject(P)
})

describe("open", () => {
  it("opens a tab, records an undo step and focuses its group", () => {
    s().open(A)
    expect(keys(0)).toEqual([refKey(refOf(A))])
    expect(steps()).toBe(1)
    expect(focusedId()).toBe(groups()[0].id)
  })

  it("opens at an index as one undo step", () => {
    s().open(A)
    s().open(B)
    const past = steps()
    s().open(net("c"), { groupId: groups()[0].id, index: 0 })
    expect(keys(0)[0]).toBe(refKey(refOf(net("c"))))
    expect(steps()).toBe(past + 1)
    s().undo()
    expect(keys(0)).toEqual([refKey(refOf(A)), refKey(refOf(B))])
  })

  it("activates an open surface without an undo step", () => {
    s().open(A)
    s().open(B)
    const past = steps()
    s().open(A)
    expect(groups()[0].active).toBe(0)
    expect(steps()).toBe(past)
  })

  it("seeds view-state fields, ignoring defaults", () => {
    s().open(net("a"), { fields: { section: "map", pie: "1" } })
    const state = slice().viewState[refKey(refOf(A))]
    expect(state.fields.section).toBe("map")
    expect(state.fields.pie).toBeUndefined()
  })

  it("ignores a descriptor of another project", () => {
    s().open({ ...A, projectId: "other" })
    expect(layout().groups).toEqual([])
  })

  it("opens into the given group and focuses it", () => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().open(C, { groupId: groups()[0].id })
    expect(keys(0)).toContain(refKey(refOf(C)))
    expect(focusedId()).toBe(groups()[0].id)
  })

  it("opens into the focused group by default", () => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().focusGroup(groups()[0].id)
    s().open(C)
    expect(keys(0)).toContain(refKey(refOf(C)))
    s().focusGroup(groups()[1].id)
    s().open(run("d"))
    expect(keys(1)).toContain(refKey(refOf(run("d"))))
  })

  it("a background open leaves focus and the shown tab alone", () => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().focusGroup(groups()[0].id)
    s().open(C, { groupId: groups()[1].id, background: true })
    expect(keys(1)).toContain(refKey(refOf(C)))
    expect(groups()[1].tabs[groups()[1].active].ref).toEqual(refOf(B))
    expect(focusedId()).toBe(groups()[0].id)
  })
})

describe("actions", () => {
  beforeEach(() => {
    s().open(A)
    s().open(B)
    s().open(C)
  })

  it("closes a tab and prunes its dirty mark", () => {
    s().markDirty(C.projectId, refOf(C))
    s().close(refOf(C))
    expect(keys(0)).toHaveLength(2)
    expect(slice().dirty).toEqual({})
  })

  it("closeOthers keeps the tab and activates it", () => {
    s().closeOthers(refOf(B))
    expect(keys(0)).toEqual([refKey(refOf(B))])
    expect(groups()[0].active).toBe(0)
  })

  it("closeAssistantTabs keeps pinned and user tabs and undoes in one step", () => {
    const id = groups()[0].id
    const flag = (ref: SurfaceRef, flags: { pinned?: boolean; byAssistant?: boolean }) =>
      useLayoutStore.setState((st) => {
        const sl = st.projects[P]
        const l = sl.history.present
        const next = {
          groups: l.groups.map((g) => ({
            ...g,
            tabs: g.tabs.map((t) => (refKey(t.ref) === refKey(ref) ? { ...t, ...flags } : t)),
          })),
        }
        return {
          projects: {
            ...st.projects,
            [P]: { ...sl, history: { ...sl.history, present: next } },
          },
        }
      })
    flag(refOf(A), { byAssistant: true })
    flag(refOf(B), { byAssistant: true, pinned: true })
    const past = steps()
    s().closeAssistantTabs(id)
    expect(keys(0)).toEqual([refKey(refOf(B)), refKey(refOf(C))])
    expect(steps()).toBe(past + 1)
    s().undo()
    expect(keys(0)).toHaveLength(3)
  })

  it("newGroup moves a tab out and focuses the new group", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    expect(groups()).toHaveLength(2)
    expect(focusedId()).toBe(groupOf(C).id)
    expect(groups()[1]).toBe(groupOf(C))
  })

  it("newGroup on the left puts the group first", () => {
    s().newGroup(refOf(C), "left", groups()[0].id)
    expect(groups()[0]).toBe(groupOf(C))
    expect(focusedId()).toBe(groups()[0].id)
  })

  it("newGroup opens a surface that is not on the stage", () => {
    s().newGroup(refOf(run("d")), "right", null, run("d"))
    expect(groups()).toHaveLength(2)
    expect(keys(1)).toEqual([refKey(refOf(run("d")))])
    expect(focusedId()).toBe(groups()[1].id)
  })

  it("newGroup at the cap is a no-op", () => {
    s().newGroup(refOf(C), "right", null)
    s().newGroup(refOf(B), "right", null)
    expect(groups()).toHaveLength(3)
    const before = layout()
    const past = steps()
    s().newGroup(refOf(run("d")), "right", null, run("d"))
    expect(layout()).toBe(before)
    expect(steps()).toBe(past)
  })

  it("newGroup respects the narrow cap", () => {
    s().setMaxGroups(2)
    s().newGroup(refOf(C), "right", null)
    s().newGroup(refOf(B), "right", null)
    expect(groups()).toHaveLength(2)
  })

  it("the focus follows move", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    s().focusGroup(groups()[0].id)
    s().move(refOf(A), groups()[1].id, 0)
    expect(keys(1)[0]).toBe(refKey(refOf(A)))
    expect(focusedId()).toBe(groups()[1].id)
  })

  it.each([1, 2])("the focus follows a move that empties its source group (to g%i)", (to) => {
    s().newGroup(refOf(B), "right", null)
    s().newGroup(refOf(C), "right", null)
    expect(groups().map((g) => g.tabs.length)).toEqual([1, 1, 1])
    s().move(refOf(A), groups()[to].id, 0)
    expect(groups()).toHaveLength(2)
    expect(focusedId()).toBe(groupOf(A).id)
  })

  it("focusGroup sets the target and ignores unknown groups", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    const first = groups()[0].id
    s().focusGroup(first)
    expect(focusedId()).toBe(first)
    s().focusGroup("nope")
    expect(focusedId()).toBe(first)
  })

  it("closing the last tab of a newGroup leaves one group, focused", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    s().close(refOf(C))
    expect(groups()).toHaveLength(1)
    expect(focusedId()).toBe(groups()[0].id)
    expect(focusedGroup(s())).toBe(groups()[0])
  })

  it("closing a group keeps the focus on the group that held it", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    s().newGroup(refOf(B), "right", null)
    s().focusGroup(groupOf(C).id)
    s().close(refOf(A))
    s().close(refOf(B))
    expect(focusedGroup(s())).toBe(groupOf(C))
  })

  it("activate is not an undo step", () => {
    const past = steps()
    s().activate(refOf(A))
    expect(groups()[0].active).toBe(0)
    expect(steps()).toBe(past)
  })

  it("pins a tab", () => {
    s().pin(refOf(A), true)
    expect(groups()[0].tabs[0].pinned).toBe(true)
  })

  it("resizes the groups", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    s().resize([30, 70])
    expect(groups().map((g) => g.size)).toEqual([30, 70])
  })

  it("undo restores a closed group, redo closes it again", () => {
    s().newGroup(refOf(C), "right", groups()[0].id)
    s().close(refOf(C))
    expect(groups()).toHaveLength(1)
    s().undo()
    expect(groups()).toHaveLength(2)
    expect(keys(1)).toEqual([refKey(refOf(C))])
    expect(focusedGroup(s())).toBeDefined()
    s().redo()
    expect(groups()).toHaveLength(1)
    expect(focusedGroup(s())).toBe(groups()[0])
  })
})

describe("maxGroups", () => {
  beforeEach(() => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().newGroup(refOf(C), "right", null)
  })

  it("setMaxGroups(2) folds three groups to two without an undo step", () => {
    const past = steps()
    s().setMaxGroups(2)
    expect(groups()).toHaveLength(2)
    expect(keys(1)).toEqual([refKey(refOf(B)), refKey(refOf(C))])
    expect(steps()).toBe(past)
    expect(s().frame.maxGroups).toBe(2)
    expect(focusedGroup(s())).toBeDefined()
  })

  it("undo past the fold stays within the cap", () => {
    // An undo step taken while three groups stand, so the undo lands on a three-group layout.
    s().pin(refOf(A), true)
    s().setMaxGroups(2)
    s().undo()
    expect(groups()).toHaveLength(2)
  })

  it("folds a project's layout when it becomes active", () => {
    s().setActiveProject("p2")
    s().setMaxGroups(2)
    s().setActiveProject(P)
    expect(groups()).toHaveLength(2)
  })

  it("is not persisted", () => {
    s().setMaxGroups(2)
    const stored = JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state
    expect(stored.frame).toEqual({ sizes: {}, chatHidden: false })
  })
})

describe("a fold that comes back", () => {
  const stage = () => groups().map((g) => g.tabs.map((t) => refKey(t.ref)))
  const k = (d: TabDescriptor) => refKey(refOf(d))
  const cap = (...caps: (1 | 2 | 3)[]) => caps.forEach((n) => s().setMaxGroups(n))
  const three = [[k(A)], [k(B)], [k(C)]]

  beforeEach(() => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().newGroup(refOf(C), "right", null)
  })

  it.each([[[2, 3]], [[1, 3]], [[2, 1, 3]]] as const)(
    "returns three groups after the caps %j",
    (caps) => {
      const before = layout()
      cap(...caps)
      expect(layout()).toEqual(before)
    },
  )

  it("comes back in part, then whole", () => {
    cap(1, 2)
    expect(stage()).toEqual([[k(A)], [k(B), k(C)]])
    cap(3)
    expect(stage()).toEqual(three)
  })

  it("adds no undo step and keeps the redo stack", () => {
    s().pin(refOf(A), true)
    s().undo()
    const { past, future } = slice().history
    cap(1, 3)
    expect(slice().history.past).toEqual(past)
    expect(slice().history.future).toEqual(future)
    expect(future).toHaveLength(1)
  })

  it.each([2, 3] as const)("shows and focuses a tab activated while folded, at cap %i", (n) => {
    cap(1)
    s().activate(refOf(C))
    cap(n)
    const group = focusedGroup(s())!
    expect(focusedRef(s())).toEqual(refOf(C))
    expect(group.tabs[group.active].ref).toEqual(refOf(C))
  })

  it.each([A, B, C])("keeps the focused tab shown through a fold and back: %o", (d) => {
    s().focusGroup(groupOf(d).id)
    cap(1)
    expect(focusedRef(s())).toEqual(refOf(d))
    cap(3)
    expect(focusedRef(s())).toEqual(refOf(d))
    expect(stage()).toEqual(three)
  })

  it.each([
    ["open", () => s().open(run("d"))],
    ["close", () => s().close(refOf(C))],
    ["move", () => s().move(refOf(C), groups()[0].id, 0)],
    ["pin", () => s().pin(refOf(A), true)],
    ["resize", () => s().resize([30, 70])],
    ["undo", () => s().undo()],
  ])("is forgotten after %s", (_, edit) => {
    // A pin taken before the fold, so undo has a step that changes the folded layout.
    s().pin(refOf(B), true)
    cap(2)
    edit()
    const after = layout()
    cap(3)
    expect(layout()).toEqual(after)
  })

  it.each([
    [
      "a move",
      () => {
        s().move(refOf(B), groups()[0].id, 1)
        s().move(refOf(C), groups()[0].id, 2)
        s().newGroup(refOf(C), "right", null)
      },
    ],
    ["a resize", () => s().resize([50, 30, 20])],
  ])("is forgotten after undoing %s that folds to the same layout", (_, step) => {
    step()
    cap(1)
    s().undo()
    const after = layout()
    cap(3)
    expect(layout()).toEqual(after)
  })

  it("outlasts focusing a group", () => {
    cap(2)
    s().focusGroup(groups()[1].id)
    cap(3)
    expect(stage()).toEqual(three)
  })

  it("folds a parked project on entry and restores it on a wider one", () => {
    s().setActiveProject("p2")
    cap(2)
    s().setActiveProject(P)
    expect(groups()).toHaveLength(2)
    s().setActiveProject("p2")
    cap(3)
    s().setActiveProject(P)
    expect(stage()).toEqual(three)
  })

  it("is not persisted", () => {
    cap(2)
    const stored = JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state
    expect(Object.keys(stored.projects[P])).toEqual(["layout", "viewState", "recent"])
  })
})

describe("no-op commits", () => {
  beforeEach(() => {
    s().open(A)
    s().open(B)
    s().newGroup(refOf(B), "right", null)
  })

  it("skips a move that changes nothing", () => {
    const before = steps()
    s().move(refOf(B), groups()[1].id, 0)
    expect(steps()).toBe(before)
  })

  it("skips a resize to the current sizes", () => {
    const before = steps()
    s().resize(groups().map((g) => g.size))
    expect(steps()).toBe(before)
  })

  it("skips a pin to the current flag", () => {
    const before = steps()
    s().pin(refOf(A), false)
    expect(steps()).toBe(before)
  })
})

describe("applyLink", () => {
  it("replaces the layout and lets undo restore the previous one", () => {
    s().open(A)
    s().open(B)
    expect(s().applyLink(groupsLayout([C]))).toBe(true)
    expect(keys(0)).toEqual([refKey(refOf(C))])
    s().undo()
    expect(keys(0)).toEqual([refKey(refOf(A)), refKey(refOf(B))])
  })

  it("treats a link that differs only in group ids as a no-op", () => {
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    const before = layout()
    const past = steps()
    const link = {
      groups: before.groups.map((g, i) => ({ ...g, id: `z${i}` })),
    }
    expect(s().applyLink(link)).toBe(true)
    expect(layout()).toBe(before)
    expect(steps()).toBe(past)
  })

  it("keeps a pinned tab pinned when its own link is read back, as on reload", () => {
    s().open(A)
    s().pin(refOf(A), true)
    const before = layout()
    const past = steps()
    // The codec never carries flags, so the decoded tab comes back unpinned.
    const decoded = groupsLayout([A])
    expect(s().applyLink(decoded)).toBe(true)
    expect(layout()).toBe(before)
    expect(steps()).toBe(past)
  })

  it("folds a link of three groups to the current cap", () => {
    s().setMaxGroups(2)
    s().open(A)
    expect(s().applyLink(groupsLayout([A], [B], [C]))).toBe(true)
    expect(groups()).toHaveLength(2)
    expect(keys(1)).toEqual([refKey(refOf(B)), refKey(refOf(C))])
  })
})

describe("applyAssistant", () => {
  const T1 = { sessionId: "s", messageId: "m1" }
  const T2 = { sessionId: "s", messageId: "m2" }

  it("replaces the present, marks the turn, leaves focus alone and adds no state entry", () => {
    s().open(A)
    const focused = focusedId()
    const past = steps()
    s().applyAssistant(P, groupsLayout([A], [B]), T1)
    expect(groups()).toHaveLength(2)
    expect(steps()).toBe(past + 1)
    expect(slice().history.past.at(-1)).toEqual({ kind: "turn", turn: T1 })
    expect(focusedId()).toBe(focused)
    expect(canUndo(s())).toBe(true)
  })

  it("marks a turn once however many steps it applies", () => {
    s().open(A)
    const past = steps()
    s().applyAssistant(P, groupsLayout([A], [B]), T1)
    s().applyAssistant(P, groupsLayout([A], [B], [C]), T1)
    expect(steps()).toBe(past + 1)
  })

  it("keeps the focus on its tab's group", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([B], [A]), T1)
    expect(focusedGroup(s())).toBe(groupOf(A))
  })

  it("folds to the current cap and keeps flags of tabs already on the stage", () => {
    s().setMaxGroups(2)
    s().open(A)
    s().pin(refOf(A), true)
    s().applyAssistant(P, groupsLayout([A], [B], [C]), T1)
    expect(groups()).toHaveLength(2)
    expect(groupOf(A).tabs[0].pinned).toBe(true)
  })

  it("applies to a project that is not the active one", () => {
    s().open(A)
    s().setActiveProject("other")
    s().applyAssistant(P, groupsLayout([A], [B]), T1)
    expect(groups()).toHaveLength(2)
  })

  it("keeps a user step made after the turn undoable above the mark", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([A], [B]), T1)
    s().open(C)
    s().undo()
    expect(H.topTurn(slice().history)).toEqual(T1)
    s().undo()
    expect(H.topTurn(slice().history)).toEqual(T1)
  })

  it("markTurn adds a mark without changing the layout", () => {
    s().open(A)
    const before = layout()
    s().markTurn(P, T1)
    expect(layout()).toBe(before)
    expect(H.topTurn(slice().history)).toEqual(T1)
  })

  it("revertAssistantTurn drops the mark and replaces the present without a future", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([A], [B]), T1)
    s().applyAssistant(P, groupsLayout([A], [B], [C]), T2)
    s().revertAssistantTurn(P, "m2", groupsLayout([A], [B]), [])
    expect(groups()).toHaveLength(2)
    expect(H.topTurn(slice().history)).toEqual(T1)
    expect(canRedo(s())).toBe(false)
  })

  it("revertAssistantTurn keeps the user's later steps but never brings the turn's tabs back", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([A, B]), T1)
    s().open(C)
    s().revertAssistantTurn(P, "m1", groupsLayout([A, C]), [])
    const keys = () => groups().flatMap((g) => g.tabs.map((t) => refKey(t.ref)))
    s().undo()
    expect(keys()).toEqual([refKey(refOf(A))])
    s().redo()
    expect(keys()).toEqual([refKey(refOf(A)), refKey(refOf(C))])
  })
})

describe("a turn's later step and its revert", () => {
  const all = () => groups().flatMap((g) => g.tabs.map((t) => refKey(t.ref)))
  const T1 = { sessionId: "s1", messageId: "m1" }

  it("applyAssistant after a user step carries the agent's new tab onto the step's snapshot", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([A, B]), T1)
    s().open(C)
    s().applyAssistant(P, groupsLayout([A, B, C, net("d")]), T1)
    s().undo()
    expect(all()).toEqual([A, B, net("d")].map((d) => refKey(refOf(d))))
    s().redo()
    expect(all()).toEqual([A, B, C, net("d")].map((d) => refKey(refOf(d))))
  })

  it("revertAssistantTurn adds the tabs the revert reopens back to the later snapshots", () => {
    s().open(A)
    s().applyAssistant(P, groupsLayout([A, B]), T1)
    s().open(C)
    // The revert reopens D, which the turn closed.
    s().revertAssistantTurn(P, "m1", groupsLayout([A, C, net("d")]), [])
    s().undo()
    expect(all()).toEqual([A, net("d")].map((d) => refKey(refOf(d))))
  })

  it("undo and redo of a demoted turn switch its section back and forth", () => {
    const section = () => slice().viewState[refKey(refOf(A))].fields.section
    s().open(A, { fields: { section: "map" } })
    s().markTurn(P, T1)
    s().demoteAssistantTurn(P, "m1", (l) => l, [
      { ref: refOf(A), before: {}, after: { section: "map" } },
    ])
    for (let i = 0; i < 2; i++) {
      s().undo()
      expect(section()).toBeUndefined()
      s().redo()
      expect(section()).toBe("map")
    }
  })
})

describe("selectors", () => {
  it("focusedGroup and focusedRef follow the focused group's shown tab", () => {
    expect(focusedGroup(s())).toBeUndefined()
    expect(focusedRef(s())).toBeUndefined()
    s().open(A)
    s().newGroup(refOf(B), "right", null)
    s().focusGroup(groups()[0].id)
    expect(focusedRef(s())).toEqual(refOf(A))
    s().focusGroup(groups()[1].id)
    expect(focusedRef(s())).toEqual(refOf(B))
  })

  it("isStageEmpty is true until a tab opens", () => {
    expect(isStageEmpty(s())).toBe(true)
    s().open(A)
    expect(isStageEmpty(s())).toBe(false)
  })
})

describe("view state", () => {
  it("survives a move and a new group", () => {
    s().open(A, { fields: { section: "map" } })
    s().open(B)
    s().setScratch(refOf(A), "results" as never, { x: 1 })
    s().newGroup(refOf(A), "right", groups()[0].id)
    s().move(refOf(A), groups()[0].id, 0)
    const state = slice().viewState[refKey(refOf(A))]
    expect(state.fields.section).toBe("map")
    expect(state.scratch).toBeDefined()
  })

  it("patches fields, clearing defaults, without touching history", () => {
    s().open(A)
    const past = slice().history.past.length
    s().setFields(refOf(A), { section: "map" })
    expect(slice().viewState[refKey(refOf(A))].fields.section).toBe("map")
    s().setFields(refOf(A), { section: "results" })
    expect(slice().viewState[refKey(refOf(A))].fields.section).toBeUndefined()
    expect(slice().history.past).toHaveLength(past)
  })

  it("is kept in memory for undo after a close", () => {
    s().open(A, { fields: { section: "map" } })
    s().close(refOf(A))
    s().undo()
    expect(slice().viewState[refKey(refOf(A))].fields.section).toBe("map")
  })
})

describe("inspector flag", () => {
  const stored = () => JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state
  const open = () => inspectorOpen(s(), refOf(A))

  it("opens and closes without leaving a flag, and is no undo step", () => {
    s().open(A)
    const past = steps()
    s().setInspector(refOf(A), true)
    expect(open()).toBe(true)
    s().setInspector(refOf(A), false)
    expect(open()).toBe(false)
    expect(slice().viewState[refKey(refOf(A))]).not.toHaveProperty("inspector")
    expect(steps()).toBe(past)
  })

  it("survives a move and a new group", () => {
    s().open(A)
    s().open(B)
    s().setInspector(refOf(A), true)
    s().newGroup(refOf(A), "right", groups()[0].id)
    expect(open()).toBe(true)
    s().move(refOf(A), groups()[0].id, 0)
    expect(open()).toBe(true)
  })

  it("survives a close and undo", () => {
    s().open(A)
    s().setInspector(refOf(A), true)
    s().close(refOf(A))
    s().undo()
    expect(open()).toBe(true)
  })

  it("round trips through storage, and a non-true value is dropped", () => {
    s().open(A)
    s().setInspector(refOf(A), true)
    const raw = JSON.parse(JSON.stringify(stored()))
    expect(parseStored(raw).projects.p1.viewState[refKey(refOf(A))].inspector).toBe(true)
    raw.projects.p1.viewState[refKey(refOf(A))].inspector = "yes"
    expect(parseStored(raw).projects.p1.viewState[refKey(refOf(A))]).not.toHaveProperty("inspector")
  })

  it("is pruned from storage when the tab is closed", () => {
    s().open(A)
    s().setInspector(refOf(A), true)
    s().close(refOf(A))
    expect(stored().projects.p1.viewState).toEqual({})
  })
})

describe("projects", () => {
  it("removeProject forgets the slice", () => {
    s().open(A)
    s().removeProject(P)
    expect(s().projects[P]).toBeUndefined()
  })

  it("keeps projects apart", () => {
    s().open(A)
    s().setActiveProject("p2")
    expect(s().projects.p2.history.present.groups).toEqual([])
    expect(layout().groups).toHaveLength(1)
  })
})

describe("persistence", () => {
  const stored = () => JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state

  it("writes the layout, flags and view state, but no undo history", () => {
    s().open(A, { fields: { section: "map" } })
    s().pin(refOf(A), true)
    const { projects } = stored()
    expect(projects.p1.layout.groups[0].tabs[0].pinned).toBe(true)
    expect(projects.p1.viewState[refKey(refOf(A))].fields.section).toBe("map")
    expect(projects.p1.history).toBeUndefined()
    expect(projects.p1.focusedGroupId).toBeUndefined()
  })

  it("round trips through parseStored", () => {
    s().open(A, { fields: { section: "map" } })
    s().newGroup(refOf(B), "right", null)
    s().pin(refOf(A), true)
    const raw = JSON.parse(JSON.stringify(stored()))
    const parsed = parseStored(raw)
    expect(parsed.projects.p1.history.present).toEqual(layout())
    expect(parsed.projects.p1.history.past).toEqual([])
    expect(parsed.projects.p1.viewState).toEqual(slice().viewState)
    expect(parsed.projects.p1.focusedGroupId).toBe("g1")
  })

  it("hydrates a stored legacy tree as groups", () => {
    const pane = (id: string, d: TabDescriptor) => ({
      type: "pane",
      id,
      tabs: [{ ref: refOf(d) }],
      active: 0,
    })
    const parsed = parseStored({
      projects: {
        p1: {
          layout: {
            root: {
              type: "split",
              id: "s1",
              dir: "h",
              children: [
                { node: pane("a", A), size: 30 },
                { node: pane("b", B), size: 70 },
              ],
            },
          },
        },
      },
    })
    const { groups: gs } = parsed.projects.p1.history.present
    expect(gs.map((g) => [g.id, g.size, g.tabs[0].ref.id])).toEqual([
      ["g1", 30, refOf(A).id],
      ["g2", 70, refOf(B).id],
    ])
  })

  it("drops view state of surfaces that are not open", () => {
    s().open(A, { fields: { section: "map" } })
    s().close(refOf(A))
    expect(stored().projects.p1.viewState).toEqual({})
  })

  it("keeps the frame's sizes and no chat flag", () => {
    s().setSizes("stage", { a: 1 })
    expect(stored().frame).toEqual({
      sizes: { stage: { a: 1 } },
      chatHidden: false,
    })
    expect(parseStored(stored()).frame).toMatchObject({
      sizes: { stage: { a: 1 } },
    })
  })

  it("ignores a stored frame.chat from an old layout", () => {
    const parsed = parseStored({
      projects: {},
      frame: { chat: false, sizes: { x: 1 } },
    })
    expect(parsed.frame).toEqual({ ...DEFAULT_FRAME, sizes: { x: 1 } })
  })

  it("rejects malformed stored layouts", () => {
    const parsed = parseStored({
      projects: {
        p1: { layout: { root: { type: "pane", tabs: "x" } }, viewState: 3 },
        p2: 7,
      },
    })
    expect(parsed.projects.p1.history.present.groups).toEqual([])
    expect(parsed.projects.p2.history.present.groups).toEqual([])
  })

  it("folds a stored layout above the cap to three groups", () => {
    const g = (d: TabDescriptor) => ({
      tabs: [{ ref: refOf(d) }],
      active: 0,
      size: 25,
    })
    const parsed = parseStored({
      projects: { p1: { layout: { groups: [g(A), g(B), g(C), g(net("d"))] } } },
    })
    expect(parsed.projects.p1.history.present.groups).toHaveLength(3)
  })

  it("deletes the old two-group key on load without migrating it", async () => {
    localStorage.setItem(LEGACY_STORAGE_KEY, JSON.stringify({ state: { projects: { p1: {} } } }))
    const { dropLegacyWorkspace } = await import("./store")
    dropLegacyWorkspace()
    expect(localStorage.getItem(LEGACY_STORAGE_KEY)).toBeNull()
  })
})

const frame = () => s().frame

describe("frame", () => {
  beforeEach(() => useLayoutStore.setState({ frame: { ...DEFAULT_FRAME } }))

  describe("mobile view", () => {
    it("showChat brings the chat forward", () => {
      s().showChat()
      expect(frame().mobileView).toBe("chat")
    })

    it("toggleChat flips mobileView", () => {
      s().toggleChat()
      expect(frame().mobileView).toBe("chat")
      s().toggleChat()
      expect(frame().mobileView).toBe("editor")
    })

    it("opening a surface brings the editor forward", () => {
      s().showChat()
      s().open(A)
      expect(frame().mobileView).toBe("editor")
    })
  })

  describe("chat hidden", () => {
    it("sets", () => {
      s().setChatHidden(true)
      expect(frame().chatHidden).toBe(true)
      s().setChatHidden(false)
      expect(frame().chatHidden).toBe(false)
    })

    it("showChat clears it", () => {
      s().setChatHidden(true)
      s().showChat()
      expect(frame().chatHidden).toBe(false)
    })

    it("round trips through parseStored", () => {
      s().setChatHidden(true)
      expect(
        parseStored(JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state).frame.chatHidden,
      ).toBe(true)
    })

    it("parses a non-boolean as false", () => {
      expect(parseFrame({ chatHidden: "yes" }).chatHidden).toBe(false)
      expect(DEFAULT_FRAME.chatHidden).toBe(false)
    })
  })

  it("keeps sizes per surface", () => {
    s().setSizes("shell", [20, 80])
    s().setSizes("editor", [50, 50])
    s().setSizes("shell", [30, 70])
    expect(frame().sizes).toEqual({ shell: [30, 70], editor: [50, 50] })
  })

  it("writes sizes, never mobileView", () => {
    s().toggleChat()
    s().setSizes("shell", [25, 75])
    const written = JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!)
    expect(written.state.frame).toEqual({
      sizes: { shell: [25, 75] },
      chatHidden: false,
    })
  })

  it("drops junk when parsing a stored frame", () => {
    expect(parseFrame("junk")).toEqual({ sizes: {}, chatHidden: false })
    expect(parseFrame({ chat: 0, sizes: null })).toEqual({
      sizes: {},
      chatHidden: false,
    })
  })
})

describe("recent", () => {
  const recent = () => slice().recent.map((r) => r.id)
  it("orders newest first and deduplicates", () => {
    s().open(A)
    s().open(B)
    s().open(A)
    expect(recent()).toEqual([refOf(A).id, refOf(B).id])
    s().activate(refOf(B))
    expect(recent()[0]).toBe(refOf(B).id)
  })
  it("leaves the store as is when the surface already heads the recents", () => {
    s().open(A)
    const before = useLayoutStore.getState().projects
    s().activate(refOf(A))
    expect(useLayoutStore.getState().projects).toBe(before)
  })
  it("caps at eight", () => {
    for (let i = 0; i < 12; i++) s().open(net(`n${i}`))
    expect(slice().recent).toHaveLength(8)
    expect(recent()[0]).toBe(refOf(net("n11")).id)
  })
  it("persists", () => {
    s().open(A)
    const stored = JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state
    expect(parseStored(stored).projects[P].recent).toEqual([refOf(A)])
  })
})

describe("canUndo and canRedo", () => {
  it("follow the history", () => {
    expect(canUndo(useLayoutStore.getState())).toBe(false)
    s().open(A)
    expect(canUndo(useLayoutStore.getState())).toBe(true)
    expect(canRedo(useLayoutStore.getState())).toBe(false)
    s().undo()
    expect(canRedo(useLayoutStore.getState())).toBe(true)
  })
})

describe("item field", () => {
  it("clears the item when the section changes without naming one", () => {
    s().open(A, { fields: { section: "results", item: "f1" } })
    s().setFields(refOf(A), { section: "map" })
    expect(slice().viewState[refKey(refOf(A))].fields).toEqual({
      section: "map",
    })
  })

  it("keeps the item when the same section is written again", () => {
    s().open(A, { fields: { section: "tables", item: "f1" } })
    s().setFields(refOf(A), { section: "tables" })
    expect(slice().viewState[refKey(refOf(A))].fields).toEqual({
      section: "tables",
      item: "f1",
    })
  })

  it("keeps an item named together with the new section", () => {
    s().open(A, { fields: { section: "tables", item: "f1" } })
    s().setFields(refOf(A), { section: "map", item: "f2" })
    expect(slice().viewState[refKey(refOf(A))].fields).toMatchObject({
      section: "map",
      item: "f2",
    })
  })

  it("drops a malformed item", () => {
    s().open(A, { fields: { item: "a b" } })
    expect(slice().viewState[refKey(refOf(A))]?.fields.item).toBeUndefined()
  })
})
