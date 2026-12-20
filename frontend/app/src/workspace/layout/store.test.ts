import { beforeEach, describe, expect, it } from "vitest"
import "../kinds"
import type { TabDescriptor } from "../kinds"
import { findTabPane, listPanes, refKey, reid, type SurfaceRef } from "./model"
import { DEFAULT_FRAME, parseFrame } from "./persistence"
import {
  LAYOUT_STORAGE_KEY,
  LEGACY_STORAGE_KEY,
  canRedo,
  canUndo,
  parseStored,
  refOf,
  useLayoutStore,
} from "./store"

const P = "p1"
const net = (path: string): TabDescriptor => ({ kind: "network", path, projectId: P })
const run = (runId: string): TabDescriptor => ({ kind: "run", runId, projectId: P })
const A = net("a")
const B = net("b")
const C = run("c")

const s = () => useLayoutStore.getState()
const slice = () => s().projects[P]
const layout = () => slice().history.present
const panes = () => listPanes(layout())
const keys = (i: number) => panes()[i].tabs.map((t) => refKey(t.ref))

beforeEach(() => {
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  s().setActiveProject(P)
})

describe("open", () => {
  it("opens a tab, records an undo step and targets its pane", () => {
    s().open(A)
    expect(keys(0)).toEqual([refKey(refOf(A))])
    expect(slice().history.past).toHaveLength(1)
    expect(slice().lastPaneId).toBe(panes()[0].id)
  })

  it("activates an open surface without an undo step", () => {
    s().open(A)
    s().open(B)
    const past = slice().history.past.length
    s().open(A)
    expect(panes()[0].active).toBe(0)
    expect(slice().history.past).toHaveLength(past)
  })

  it("seeds view-state fields, ignoring defaults", () => {
    s().open(net("a"), { fields: { section: "map", pie: "1" } })
    const state = slice().viewState[refKey(refOf(A))]
    expect(state.fields.section).toBe("map")
    expect(state.fields.pie).toBeUndefined()
  })

  it("ignores a descriptor of another project", () => {
    s().open({ ...A, projectId: "other" })
    expect(layout().root).toBeNull()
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
    expect(panes()[0].active).toBe(0)
  })

  it("closeAssistantTabs keeps pinned and user tabs and undoes in one step", () => {
    const id = panes()[0].id
    const flag = (ref: SurfaceRef, flags: { pinned?: boolean; byAssistant?: boolean }) =>
      useLayoutStore.setState((st) => {
        const sl = st.projects[P]
        const l = sl.history.present
        const edit = (n: typeof l.root): typeof l.root =>
          n && n.type === "pane"
            ? {
                ...n,
                tabs: n.tabs.map((t) => (refKey(t.ref) === refKey(ref) ? { ...t, ...flags } : t)),
              }
            : n
        return {
          projects: {
            ...st.projects,
            [P]: { ...sl, history: { ...sl.history, present: { ...l, root: edit(l.root) } } },
          },
        }
      })
    flag(refOf(A), { byAssistant: true })
    flag(refOf(B), { byAssistant: true, pinned: true })
    const past = slice().history.past.length
    s().closeAssistantTabs(id)
    expect(keys(0)).toEqual([refKey(refOf(B)), refKey(refOf(C))])
    expect(slice().history.past).toHaveLength(past + 1)
    s().undo()
    expect(keys(0)).toHaveLength(3)
  })

  it("splits a tab out and remembers the new pane as the target", () => {
    s().split(refOf(C), panes()[0].id, "right")
    expect(panes()).toHaveLength(2)
    expect(slice().lastPaneId).toBe(findTabPane(layout(), refOf(C))!.id)
  })

  it("moves a tab between panes", () => {
    s().split(refOf(C), panes()[0].id, "right")
    s().move(refOf(A), panes()[1].id, 0)
    expect(keys(1)[0]).toBe(refKey(refOf(A)))
    expect(slice().lastPaneId).toBe(panes()[1].id)
  })

  it("touchPane sets the default target and ignores unknown panes", () => {
    s().split(refOf(C), panes()[0].id, "right")
    const first = panes()[0].id
    s().touchPane(first)
    expect(slice().lastPaneId).toBe(first)
    s().touchPane("nope")
    expect(slice().lastPaneId).toBe(first)
  })

  it("activate is not an undo step", () => {
    const past = slice().history.past.length
    s().activate(refOf(A))
    expect(panes()[0].active).toBe(0)
    expect(slice().history.past).toHaveLength(past)
  })

  it("pins a tab", () => {
    s().pin(refOf(A), true)
    expect(panes()[0].tabs[0].pinned).toBe(true)
  })

  it("moves to a new pane at a gap and resizes", () => {
    s().split(refOf(C), panes()[0].id, "right")
    const root = layout().root!
    if (root.type !== "split") throw new Error("expected a split")
    s().resize(root.id, [30, 70])
    const next = layout().root!
    if (next.type !== "split") throw new Error("expected a split")
    expect(next.children.map((c) => c.size)).toEqual([30, 70])
    s().insertAtGap(refOf(A), root.id, 1)
    expect(panes()).toHaveLength(3)
  })

  it("undoes and redoes, keeping the target pane valid", () => {
    s().split(refOf(C), panes()[0].id, "right")
    const split = slice().lastPaneId
    s().undo()
    expect(panes()).toHaveLength(1)
    expect(slice().lastPaneId).toBe(panes()[0].id)
    s().redo()
    expect(panes()).toHaveLength(2)
    expect(split).toBeTruthy()
  })
})

describe("no-op commits", () => {
  beforeEach(() => {
    s().open(A)
    s().open(B)
    s().split(refOf(B), panes()[0].id, "right")
  })

  const steps = () => slice().history.past.length

  it("skips a move that changes nothing", () => {
    const before = steps()
    s().move(refOf(B), panes()[1].id, 0)
    expect(steps()).toBe(before)
  })

  it("skips a resize to the current sizes", () => {
    const root = layout().root!
    if (root.type !== "split") throw new Error("expected a split")
    const before = steps()
    s().resize(
      root.id,
      root.children.map((c) => c.size),
    )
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
    const prev = layout()
    s().open(B)
    s().applyLink({ root: null })
    expect(layout().root).toBeNull()
    s().undo()
    expect(layout().root).not.toBeNull()
    expect(prev.root).not.toBeNull()
  })

  it("treats a link that differs only in node ids as a no-op", () => {
    s().open(A)
    s().open(B)
    s().split(refOf(B), panes()[0].id, "right")
    s().close(refOf(A))
    const before = layout()
    // A reload decodes the link with fresh ids; the stored layout kept the ones operations gave it.
    expect(reid(before)).not.toEqual(before)
    const past = slice().history.past.length

    expect(s().applyLink(reid(before))).toBe(true)
    expect(layout()).toBe(before)
    expect(slice().history.past).toHaveLength(past)
  })

  it("keeps a pinned tab pinned when its own link is read back, as on reload", () => {
    s().open(A)
    s().pin(refOf(A), true)
    const before = layout()
    const past = slice().history.past.length
    // The codec never carries flags, so the decoded tab comes back unpinned.
    const decoded = reid({
      root: { ...panes()[0], tabs: [{ ref: refOf(A), pinned: false, byAssistant: false }] },
    })

    expect(s().applyLink(decoded)).toBe(true)
    expect(layout()).toBe(before)
    expect(slice().history.past).toHaveLength(past)
  })

  it("refuses more than four panes", () => {
    s().open(A)
    const before = layout()
    const pane = (id: string, k: SurfaceRef) => ({
      type: "pane" as const,
      id,
      tabs: [{ ref: k, pinned: false, byAssistant: false }],
      active: 0,
    })
    const five = {
      root: {
        type: "split" as const,
        id: "s",
        dir: "h" as const,
        children: ["1", "2", "3", "4", "5"].map((i) => ({
          node: pane(i, { kind: "network", id: i }),
          size: 20,
        })),
      },
    }
    s().applyLink(five)
    expect(layout()).toBe(before)
  })
})

describe("view state", () => {
  it("survives a move and a split", () => {
    s().open(A, { fields: { section: "map" } })
    s().open(B)
    s().setScratch(refOf(A), "results" as never, { x: 1 })
    s().split(refOf(A), panes()[0].id, "right")
    s().move(refOf(A), panes()[0].id, 0)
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

describe("projects", () => {
  it("removeProject forgets the slice", () => {
    s().open(A)
    s().removeProject(P)
    expect(s().projects[P]).toBeUndefined()
  })

  it("keeps projects apart", () => {
    s().open(A)
    s().setActiveProject("p2")
    expect(s().projects.p2.history.present.root).toBeNull()
    expect(slice().history.present.root).not.toBeNull()
  })
})

describe("persistence", () => {
  const stored = () => JSON.parse(localStorage.getItem(LAYOUT_STORAGE_KEY)!).state

  it("writes the layout, flags and view state, but no undo history", () => {
    s().open(A, { fields: { section: "map" } })
    s().pin(refOf(A), true)
    const { projects } = stored()
    expect(projects.p1.layout.root.tabs[0].pinned).toBe(true)
    expect(projects.p1.viewState[refKey(refOf(A))].fields.section).toBe("map")
    expect(projects.p1.history).toBeUndefined()
  })

  it("round trips through parseStored", () => {
    s().open(A, { fields: { section: "map" } })
    s().split(refOf(B), "p1", "right")
    s().open(B)
    s().pin(refOf(A), true)
    const raw = JSON.parse(JSON.stringify(stored()))
    const parsed = parseStored(raw)
    expect(parsed.projects.p1.history.present).toEqual(layout())
    expect(parsed.projects.p1.history.past).toEqual([])
    expect(parsed.projects.p1.viewState).toEqual(slice().viewState)
  })

  it("drops view state of surfaces that are not open", () => {
    s().open(A, { fields: { section: "map" } })
    s().close(refOf(A))
    expect(stored().projects.p1.viewState).toEqual({})
  })

  it("keeps the frame's sizes and no chat flag", () => {
    s().setSizes("stage", { a: 1 })
    expect(stored().frame).toEqual({ sizes: { stage: { a: 1 } }, chatHidden: false })
    expect(parseStored(stored()).frame).toMatchObject({ sizes: { stage: { a: 1 } } })
  })

  it("ignores a stored frame.chat from an old layout", () => {
    const parsed = parseStored({ projects: {}, frame: { chat: false, sizes: { x: 1 } } })
    expect(parsed.frame).toEqual({ sizes: { x: 1 }, chatHidden: false, mobileView: "editor" })
  })

  it("rejects malformed stored layouts", () => {
    const parsed = parseStored({
      projects: {
        p1: { layout: { root: { type: "pane", tabs: "x" } }, viewState: 3 },
        p2: 7,
      },
    })
    expect(parsed.projects.p1.history.present.root).toBeNull()
    expect(parsed.projects.p2.history.present.root).toBeNull()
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
    it("toggles and sets", () => {
      s().toggleChatHidden()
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
    expect(written.state.frame).toEqual({ sizes: { shell: [25, 75] }, chatHidden: false })
  })

  it("drops junk when parsing a stored frame", () => {
    expect(parseFrame("junk")).toEqual({ sizes: {}, chatHidden: false })
    expect(parseFrame({ chat: 0, sizes: null })).toEqual({ sizes: {}, chatHidden: false })
  })
})

describe("open target", () => {
  it("defaults to the pane last interacted with", () => {
    s().open(A)
    s().split(refOf(B), "p1", "right")
    expect(panes()).toHaveLength(2)
    s().touchPane(panes()[1].id)
    s().open(C)
    expect(keys(1)).toContain(refKey(refOf(C)))
    s().touchPane(panes()[0].id)
    s().open(run("d"))
    expect(keys(0)).toContain(refKey(refOf(run("d"))))
  })
})

describe("place", () => {
  const ref = (d: TabDescriptor) => refOf(d)
  it("an open-split drop is one undo step", () => {
    s().open(A)
    s().open(B)
    const past = slice().history.past.length
    s().place(C, {
      op: "openSplit",
      ref: ref(C),
      paneId: panes()[0].id,
      edge: "right",
    })
    expect(panes()).toHaveLength(2)
    expect(keys(1)).toEqual([refKey(ref(C))])
    expect(slice().history.past).toHaveLength(past + 1)
    s().undo()
    expect(panes()).toHaveLength(1)
    expect(keys(0)).toEqual([refKey(ref(A)), refKey(ref(B))])
  })
  it("an open drop inserts at the index", () => {
    s().open(A)
    s().open(B)
    s().place(C, { op: "open", ref: ref(C), paneId: panes()[0].id, index: 1 })
    expect(keys(0)).toEqual([refKey(ref(A)), refKey(ref(C)), refKey(ref(B))])
  })
  it("opens the first tab on an empty stage", () => {
    s().place(A, { op: "open", ref: ref(A), paneId: null, index: 0 })
    expect(keys(0)).toEqual([refKey(ref(A))])
  })
  it("an open-gap drop adds a pane at the gap", () => {
    s().open(A)
    s().openBeside(B)
    const split = (layout().root as { id: string }).id
    s().place(C, { op: "openGap", ref: ref(C), splitId: split, index: 1 })
    expect(panes().map((p) => p.tabs[0].ref.id)).toEqual([ref(A).id, ref(C).id, ref(B).id])
  })
})

describe("openBeside", () => {
  it("opens an empty stage", () => {
    s().openBeside(A)
    expect(keys(0)).toEqual([refKey(refOf(A))])
  })
  it("creates a pane to the right of the target", () => {
    s().open(A)
    s().openBeside(B)
    expect(panes()).toHaveLength(2)
    expect(keys(0)).toEqual([refKey(refOf(A))])
    expect(keys(1)).toEqual([refKey(refOf(B))])
  })
  it("activates a surface that is already open", () => {
    s().open(A)
    s().open(B)
    s().openBeside(A)
    expect(panes()).toHaveLength(1)
    expect(panes()[0].active).toBe(0)
  })
  it("opens a tab in the target pane at four panes", () => {
    for (const p of ["1", "2", "3", "4"]) s().openBeside(net(p))
    expect(panes()).toHaveLength(4)
    s().openBeside(net("5"))
    expect(panes()).toHaveLength(4)
    expect(panes().flatMap((p) => p.tabs)).toHaveLength(5)
    expect(keys(3)).toContain(refKey(refOf(net("5"))))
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
