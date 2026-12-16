import { describe, expect, it } from "vitest"
import {
  MAX_PANES,
  activate,
  apply,
  close,
  findPane,
  findTabPane,
  insertAtGap,
  listPanes,
  moveTab,
  normalize,
  open,
  pin,
  refKey,
  reid,
  resize,
  splitAt,
  type Layout,
  type Node,
  type Pane,
  type Split,
  type SurfaceRef,
} from "./model"

const ref = (kind: string, id: string): SurfaceRef => ({ kind, id })
const A = ref("map", "a")
const B = ref("network", "b")
const C = ref("report", "c")
const D = ref("run", "d")
const E = ref("inputs", "e")

const tab = (r: SurfaceRef) => ({ ref: r, pinned: false, byAssistant: false })
const pane = (id: string, refs: SurfaceRef[], active = 0): Pane => ({
  type: "pane",
  id,
  tabs: refs.map(tab),
  active,
})
const split = (id: string, dir: "h" | "v", children: [Node, number][]): Split => ({
  type: "split",
  id,
  dir,
  children: children.map(([node, size]) => ({ node, size })),
})
const L = (root: Node | null): Layout => ({ root })
const keys = (l: Layout) => listPanes(l).map((p) => p.tabs.map((t) => refKey(t.ref)))

describe("helpers", () => {
  it("builds the surface key", () => {
    expect(refKey(A)).toBe("map:a")
  })
  it("lists panes in order and finds by id and by tab", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 50],
        [pane("p2", [B]), 50],
      ]),
    )
    expect(listPanes(l).map((p) => p.id)).toEqual(["p1", "p2"])
    expect(findPane(l, "p2")?.id).toBe("p2")
    expect(findPane(l, "zz")).toBeUndefined()
    expect(findTabPane(l, B)?.id).toBe("p2")
    expect(findTabPane(l, C)).toBeUndefined()
    expect(listPanes(L(null))).toEqual([])
  })
  it("reid renumbers deterministically", () => {
    const l = L(
      split("x", "h", [
        [pane("y", [A]), 50],
        [pane("z", [B]), 50],
      ]),
    )
    const r = reid(l)
    expect(r.root?.id).toBe("s1")
    expect(listPanes(r).map((p) => p.id)).toEqual(["p1", "p2"])
  })
})

describe("open", () => {
  it("creates a pane on an empty layout", () => {
    const l = open(L(null), A)
    expect(keys(l)).toEqual([["map:a"]])
    expect(listPanes(l)[0].id).toBe("p1")
  })
  it("appends to the target pane and activates it", () => {
    const l = open(L(pane("p1", [A])), B, "p1")
    expect(keys(l)).toEqual([["map:a", "network:b"]])
    expect(listPanes(l)[0].active).toBe(1)
  })
  it("falls back to the first pane without a target", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 50],
        [pane("p2", [B]), 50],
      ]),
    )
    expect(keys(open(l, C))).toEqual([["map:a", "report:c"], ["network:b"]])
    expect(keys(open(l, C, "nope"))).toEqual([["map:a", "report:c"], ["network:b"]])
  })
  it("activates where it already sits instead of copying", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 50],
        [pane("p2", [B, C], 0), 50],
      ]),
    )
    const r = open(l, C, "p1")
    expect(keys(r)).toEqual([["map:a"], ["network:b", "report:c"]])
    expect(findPane(r, "p2")?.active).toBe(1)
  })
  it("sets flags on a new tab", () => {
    const l = open(L(null), A, undefined, { byAssistant: true })
    expect(listPanes(l)[0].tabs[0]).toEqual({ ref: A, pinned: false, byAssistant: true })
  })
})

describe("close and activate", () => {
  it("closes a tab and keeps active in range", () => {
    const l = L(pane("p1", [A, B, C], 2))
    const r = close(l, C)
    expect(findPane(r, "p1")?.active).toBe(1)
    expect(findPane(close(L(pane("p1", [A, B, C], 2)), A), "p1")?.active).toBe(1)
  })
  it("keeps an emptied only pane", () => {
    const r = close(L(pane("p1", [A])), A)
    expect(r.root).toEqual(pane("p1", []))
  })
  it("removes an emptied pane and collapses the split", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 40],
        [pane("p2", [B]), 60],
      ]),
    )
    const r = close(l, A)
    expect(r.root).toEqual(pane("p2", [B]))
  })
  it("rebalances sizes after removal", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 20],
        [pane("p2", [B]), 30],
        [pane("p3", [C]), 50],
      ]),
    )
    const r = close(l, A).root as Split
    expect(r.children.map((c) => c.size)).toEqual([38, 62])
  })
  it("ignores unknown refs", () => {
    const l = L(pane("p1", [A]))
    expect(close(l, B)).toBe(l)
  })
  it("activate selects without other changes", () => {
    const r = activate(L(pane("p1", [A, B])), B)
    expect(findPane(r, "p1")?.active).toBe(1)
    const l = L(pane("p1", [A, B], 1))
    expect(activate(l, B)).toBe(l)
    expect(activate(l, C)).toBe(l)
  })
})

describe("moveTab", () => {
  const l = L(
    split("s1", "h", [
      [pane("p1", [A, B]), 50],
      [pane("p2", [C]), 50],
    ]),
  )
  it("moves across panes at an index and activates it", () => {
    const r = moveTab(l, A, "p2", 0)
    expect(keys(r)).toEqual([["network:b"], ["map:a", "report:c"]])
    expect(findPane(r, "p2")?.active).toBe(0)
  })
  it("reorders inside a pane", () => {
    const r = moveTab(L(pane("p1", [A, B, C])), A, "p1", 2)
    expect(keys(r)).toEqual([["network:b", "report:c", "map:a"]])
  })
  it("clamps the index", () => {
    expect(keys(moveTab(l, A, "p2", 99))[1]).toEqual(["report:c", "map:a"])
  })
  it("drops the source pane when it empties", () => {
    const r = moveTab(l, C, "p1", 1)
    expect(r.root).toMatchObject({ type: "pane", id: "p1" })
  })
  it("keeps flags", () => {
    const pinned = pin(l, A, true)
    const r = moveTab(pinned, A, "p2", 0)
    expect(findPane(r, "p2")?.tabs[0].pinned).toBe(true)
  })
  it("ignores unknown ref or pane", () => {
    expect(moveTab(l, D, "p2", 0)).toBe(l)
    expect(moveTab(l, A, "zz", 0)).toBe(l)
  })
})

describe("splitAt", () => {
  const one = L(pane("p1", [A, B]))
  it("splits right", () => {
    const r = splitAt(one, B, "p1", "right")
    expect(keys(r)).toEqual([["map:a"], ["network:b"]])
    const s = r.root as Split
    expect(s.dir).toBe("h")
    expect(s.children.map((c) => c.size)).toEqual([50, 50])
  })
  it("splits left, top and bottom with the right order and direction", () => {
    expect(keys(splitAt(one, B, "p1", "left"))).toEqual([["network:b"], ["map:a"]])
    const top = splitAt(one, B, "p1", "top")
    expect((top.root as Split).dir).toBe("v")
    expect(keys(top)).toEqual([["network:b"], ["map:a"]])
    expect(keys(splitAt(one, B, "p1", "bottom"))).toEqual([["map:a"], ["network:b"]])
  })
  it("accepts a ref that is not on the stage yet", () => {
    expect(keys(splitAt(one, C, "p1", "right"))).toEqual([["map:a", "network:b"], ["report:c"]])
  })
  it("is a no-op for a sole tab dropped on its own pane", () => {
    const l = L(pane("p1", [A]))
    expect(splitAt(l, A, "p1", "left")).toBe(l)
  })
  it("flattens into a parent of the same direction, halving the target share", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A, B]), 60],
        [pane("p2", [C]), 40],
      ]),
    )
    const r = splitAt(l, B, "p1", "right").root as Split
    expect(r.children.map((c) => c.size)).toEqual([30, 30, 40])
    expect(r.children.every((c) => c.node.type === "pane")).toBe(true)
  })
  it("nests when the direction differs", () => {
    const l = L(
      split("s1", "h", [
        [pane("p1", [A, B]), 60],
        [pane("p2", [C]), 40],
      ]),
    )
    const r = splitAt(l, B, "p1", "bottom").root as Split
    expect(r.children[0].node.type).toBe("split")
    expect(r.children[0].size).toBe(60)
  })
  it("returns the layout unchanged for a fifth pane", () => {
    let l = L(pane("p1", [A, B, C, D, E]))
    l = splitAt(l, B, "p1", "right")
    l = splitAt(l, C, "p1", "right")
    l = splitAt(l, D, "p1", "right")
    expect(listPanes(l)).toHaveLength(MAX_PANES)
    expect(splitAt(l, E, "p1", "right")).toBe(l)
  })
  it("allows moving a sole tab at the cap", () => {
    const four = L(
      split("s1", "h", [
        [pane("p1", [A]), 25],
        [pane("p2", [B]), 25],
        [pane("p3", [C]), 25],
        [pane("p4", [D, E]), 25],
      ]),
    )
    const r = splitAt(four, A, "p4", "bottom")
    expect(listPanes(r)).toHaveLength(4)
  })
})

describe("insertAtGap", () => {
  const l = L(
    split("s1", "h", [
      [pane("p1", [A]), 50],
      [pane("p2", [B, C]), 50],
    ]),
  )
  it("adds a pane between siblings with a fair share", () => {
    const r = insertAtGap(l, C, "s1", 1)
    expect(keys(r)).toEqual([["map:a"], ["report:c"], ["network:b"]])
    expect((r.root as Split).children.map((c) => c.size)).toEqual([34, 33, 33])
  })
  it("supports the ends", () => {
    expect(keys(insertAtGap(l, C, "s1", 0))[0]).toEqual(["report:c"])
    expect(keys(insertAtGap(l, C, "s1", 2))[2]).toEqual(["report:c"])
  })
  it("ignores an unknown split", () => {
    expect(insertAtGap(l, C, "zz", 1)).toBe(l)
  })
  it("respects the pane cap", () => {
    const four = L(
      split("s1", "h", [
        [pane("p1", [A]), 25],
        [pane("p2", [B]), 25],
        [pane("p3", [C]), 25],
        [pane("p4", [D, E]), 25],
      ]),
    )
    expect(insertAtGap(four, E, "s1", 1)).toBe(four)
  })
})

describe("resize and pin", () => {
  const l = L(
    split("s1", "h", [
      [pane("p1", [A]), 50],
      [pane("p2", [B]), 50],
    ]),
  )
  it("sets sizes in whole percent", () => {
    const r = resize(l, "s1", [30.4, 69.6]).root as Split
    expect(r.children.map((c) => c.size)).toEqual([30, 70])
  })
  it("rebalances to 100", () => {
    const r = resize(l, "s1", [1, 3]).root as Split
    expect(r.children.map((c) => c.size)).toEqual([25, 75])
  })
  it("ignores a wrong length, unknown split or bad sizes", () => {
    expect(resize(l, "s1", [100])).toBe(l)
    expect(resize(l, "zz", [50, 50])).toBe(l)
    expect(resize(l, "s1", [Number.NaN, 50])).toBe(l)
  })
  it("pins and unpins", () => {
    const r = pin(l, B, true)
    expect(findTabPane(r, B)?.tabs[0].pinned).toBe(true)
    expect(findTabPane(pin(r, B, false), B)?.tabs[0].pinned).toBe(false)
    expect(pin(l, C, true)).toBe(l)
  })
})

describe("apply", () => {
  it("replaces the layout with a normalized one", () => {
    const next = L(pane("q", [A, A]))
    expect(apply(L(pane("p1", [B])), next).root).toEqual(pane("q", [A]))
  })
  it("rejects more than four panes", () => {
    const cur = L(pane("p1", [A]))
    const five = L(
      split("s", "h", [
        [pane("a", [A]), 20],
        [pane("b", [B]), 20],
        [pane("c", [C]), 20],
        [pane("d", [D]), 20],
        [pane("e", [E]), 20],
      ]),
    )
    expect(apply(cur, five)).toBe(cur)
  })
  it("keeps the flags of tabs already on the stage", () => {
    const cur = pin(L(pane("p1", [A, B])), B, true)
    const r = apply(cur, L(pane("q", [B, C])))
    expect(r.root).toEqual({ ...pane("q", [B, C]), tabs: [{ ...tab(B), pinned: true }, tab(C)] })
  })
  it("gives every child of a merged split at least 1 percent", () => {
    const nested = L(
      split("s1", "h", [
        [
          split("s2", "h", [
            [pane("a", [A]), 1],
            [pane("b", [B]), 99],
          ]),
          30,
        ],
        [pane("c", [C]), 70],
      ]),
    )
    const r = normalize(nested).root as Split
    expect(r.children.map((c) => c.size)).toEqual([1, 30, 69])
  })
})

describe("normalize invariants", () => {
  it("dedupes surfaces keeping the first", () => {
    const l = normalize(
      L(
        split("s1", "h", [
          [pane("p1", [A, B]), 50],
          [pane("p2", [B, C]), 50],
        ]),
      ),
    )
    expect(keys(l)).toEqual([["map:a", "network:b"], ["report:c"]])
  })
  it("removes empty panes unless only", () => {
    const l = normalize(
      L(
        split("s1", "h", [
          [pane("p1", []), 50],
          [pane("p2", [A]), 50],
        ]),
      ),
    )
    expect(l.root).toEqual(pane("p2", [A]))
    expect(
      normalize(
        L(
          split("s1", "h", [
            [pane("p1", []), 50],
            [pane("p2", []), 50],
          ]),
        ),
      ).root,
    ).toEqual(pane("p1", []))
  })
  it("collapses single-child splits", () => {
    expect(normalize(L(split("s1", "h", [[pane("p1", [A]), 100]]))).root).toEqual(pane("p1", [A]))
  })
  it("flattens same-direction nesting and scales sizes", () => {
    const inner = split("s2", "h", [
      [pane("p2", [B]), 50],
      [pane("p3", [C]), 50],
    ])
    const r = normalize(
      L(
        split("s1", "h", [
          [pane("p1", [A]), 50],
          [inner, 50],
        ]),
      ),
    ).root as Split
    expect(r.children.map((c) => c.size)).toEqual([50, 25, 25])
    expect(r.children.map((c) => c.node.type)).toEqual(["pane", "pane", "pane"])
  })
  it("flattens a child that collapses into the parent direction", () => {
    const inner = split("s2", "v", [
      [
        split("s3", "h", [
          [pane("p2", [B]), 50],
          [pane("p3", [C]), 50],
        ]),
        100,
      ],
    ])
    const r = normalize(
      L(
        split("s1", "h", [
          [pane("p1", [A]), 50],
          [inner, 50],
        ]),
      ),
    ).root as Split
    expect(r.children).toHaveLength(3)
  })
  it("clamps active", () => {
    expect((normalize(L(pane("p1", [A], 5))).root as Pane).active).toBe(0)
    expect((normalize(L(pane("p1", [A], -1))).root as Pane).active).toBe(0)
  })
  it("rounds sizes to a sum of 100 and handles zero totals", () => {
    const r = normalize(
      L(
        split("s1", "h", [
          [pane("p1", [A]), 33.3],
          [pane("p2", [B]), 33.3],
          [pane("p3", [C]), 33.3],
        ]),
      ),
    ).root as Split
    expect(r.children.reduce((n, c) => n + c.size, 0)).toBe(100)
    const z = normalize(
      L(
        split("s1", "h", [
          [pane("p1", [A]), 0],
          [pane("p2", [B]), 0],
        ]),
      ),
    ).root as Split
    expect(z.children.map((c) => c.size)).toEqual([50, 50])
  })
  it("is idempotent and maps null to null", () => {
    expect(normalize(L(null)).root).toBeNull()
    const l = L(
      split("s1", "h", [
        [pane("p1", [A]), 33],
        [pane("p2", [B]), 67],
      ]),
    )
    expect(normalize(normalize(l))).toEqual(normalize(l))
  })
})
