import { describe, expect, it } from "vitest"
import {
  EMPTY_LAYOUT,
  activate,
  apply,
  close,
  findGroup,
  findTabGroup,
  fold,
  listTabs,
  mainGroup,
  moveTab,
  newGroup,
  normalize,
  open,
  pin,
  refKey,
  resize,
  sideGroup,
  type Group,
  type Layout,
  type SurfaceRef,
} from "./model"

const ref = (kind: string, id: string): SurfaceRef => ({ kind, id })
const A = ref("map", "a")
const B = ref("network", "b")
const C = ref("report", "c")
const D = ref("run", "d")

const tab = (r: SurfaceRef, pinned = false) => ({
  ref: r,
  pinned,
  byAssistant: false,
})
const group = (id: string, refs: SurfaceRef[], size: number, active = 0): Group => ({
  id,
  tabs: refs.map((r) => tab(r)),
  active,
  size,
})
const keys = (g: Group | undefined) => g?.tabs.map((t) => refKey(t.ref)) ?? []
const sizes = (l: Layout) => l.groups.map((g) => g.size)

const two: Layout = { groups: [group("g1", [A], 50), group("g2", [B], 50)] }
const three: Layout = {
  groups: [group("g1", [A], 40), group("g2", [B], 30), group("g3", [C], 30)],
}

describe("open", () => {
  it("creates g1 on an empty stage", () => {
    const l = open(EMPTY_LAYOUT, A)
    expect(l.groups).toHaveLength(1)
    expect(l.groups[0]).toMatchObject({ id: "g1", size: 100, active: 0 })
    expect(keys(l.groups[0])).toEqual(["map:a"])
  })

  it("activates a surface already on the stage where it is", () => {
    const l = open({ groups: [group("g1", [A, B], 50), group("g2", [C], 50)] }, B, "g2")
    expect(l.groups[0].active).toBe(1)
    expect(keys(l.groups[1])).toEqual(["report:c"])
  })

  it("falls back to the first group for an unknown group id", () => {
    expect(keys(open(two, C, "nope").groups[0])).toEqual(["map:a", "report:c"])
  })

  it("applies flags to the new tab", () => {
    const l = open(EMPTY_LAYOUT, A, undefined, {
      byAssistant: true,
      pinned: true,
    })
    expect(l.groups[0].tabs[0]).toMatchObject({
      byAssistant: true,
      pinned: true,
    })
  })
})

describe("close", () => {
  it("closing the last tab closes the group and gives its width to the left neighbour", () => {
    const l = close(three, C)
    expect(l.groups.map((g) => g.id)).toEqual(["g1", "g2"])
    expect(sizes(l)).toEqual([40, 60])
  })

  it("gives the first group's width to the right neighbour", () => {
    expect(sizes(close(three, A))).toEqual([70, 30])
  })

  it("keeps the group when tabs remain", () => {
    const l = close({ groups: [group("g1", [A, B], 100, 1)] }, B)
    expect(l.groups[0]).toMatchObject({ active: 0 })
    expect(keys(l.groups[0])).toEqual(["map:a"])
  })

  it("closing the only tab leaves an empty layout", () => {
    expect(close(open(EMPTY_LAYOUT, A), A)).toEqual(EMPTY_LAYOUT)
  })
})

describe("activate", () => {
  it("selects the tab in its group", () => {
    const l = activate({ groups: [group("g1", [A, B], 100)] }, B)
    expect(l.groups[0].active).toBe(1)
  })
})

describe("moveTab", () => {
  it("moves a tab between groups at an index", () => {
    const l = moveTab({ groups: [group("g1", [A, B], 50), group("g2", [C], 50)] }, A, "g2", 0)
    expect(keys(l.groups[0])).toEqual(["network:b"])
    expect(keys(l.groups[1])).toEqual(["map:a", "report:c"])
    expect(l.groups[1].active).toBe(0)
  })

  it("closes the source group when it empties", () => {
    const l = moveTab(two, A, "g2", 1)
    expect(l.groups).toHaveLength(1)
    expect(keys(l.groups[0])).toEqual(["network:b", "map:a"])
    expect(sizes(l)).toEqual([100])
  })

  it("reorders inside one group", () => {
    const l = moveTab({ groups: [group("g1", [A, B, C], 100)] }, A, "g1", 2)
    expect(keys(l.groups[0])).toEqual(["network:b", "report:c", "map:a"])
  })
})

describe("newGroup", () => {
  const opts = { of: "g1", max: 3 }

  it("inserts to the right of a group and halves it", () => {
    const l = newGroup({ groups: [group("g1", [A, B], 100)] }, B, {
      ...opts,
      side: "right",
    })
    expect(l.groups.map((g) => keys(g))).toEqual([["map:a"], ["network:b"]])
    expect(sizes(l)).toEqual([50, 50])
  })

  it("inserts to the left of a group", () => {
    const l = newGroup(two, C, { side: "left", of: "g2", max: 3 })
    expect(l.groups.map((g) => keys(g))).toEqual([["map:a"], ["report:c"], ["network:b"]])
    expect(sizes(l)).toEqual([50, 25, 25])
  })

  it("places at the workspace edges when of is null", () => {
    const left = newGroup(two, C, { side: "left", of: null, max: 3 })
    expect(keys(left.groups[0])).toEqual(["report:c"])
    const right = newGroup(two, C, { side: "right", of: null, max: 3 })
    expect(keys(right.groups[2])).toEqual(["report:c"])
    // Half of the widest group (leftmost on a tie) goes to the new one.
    expect(sizes(right)).toEqual([25, 50, 25])
  })

  it("uses an explicit size, borrowed from the anchor", () => {
    const l = newGroup(two, C, { side: "right", of: "g2", max: 3, size: 20 })
    expect(sizes(l)).toEqual([50, 30, 20])
  })

  it("refuses a 4th group at max 3", () => {
    expect(newGroup(three, D, { side: "right", of: "g3", max: 3 })).toBe(three)
  })

  it("refuses a 3rd group at max 2", () => {
    expect(newGroup(two, C, { side: "right", of: "g2", max: 2 })).toBe(two)
  })

  it("allows a move that keeps the group count within max", () => {
    const l = newGroup(three, C, { side: "left", of: "g1", max: 3 })
    expect(l.groups).toHaveLength(3)
    expect(keys(l.groups[0])).toEqual(["report:c"])
  })

  it("is a no-op for the sole tab of the sole group", () => {
    const one = open(EMPTY_LAYOUT, A)
    expect(newGroup(one, A, { side: "right", of: "g1", max: 3 })).toBe(one)
  })

  it("creates the first group on an empty stage", () => {
    const l = newGroup(EMPTY_LAYOUT, A, { side: "right", of: null, max: 3 })
    expect(l.groups).toHaveLength(1)
    expect(sizes(l)).toEqual([100])
  })
})

describe("resize / pin / normalize", () => {
  it("resize sets sizes as whole percents summing to 100", () => {
    expect(sizes(resize(three, [20, 30, 50]))).toEqual([20, 30, 50])
  })

  it("resize ignores a mismatched size list", () => {
    expect(resize(three, [50, 50])).toBe(three)
  })

  it("pin sets the flag", () => {
    expect(pin(two, B, true).groups[1].tabs[0].pinned).toBe(true)
  })

  it("normalize drops empties, dedupes, clamps, renumbers and rebalances by largest remainder", () => {
    const l = normalize({
      groups: [
        group("x", [], 10),
        group("y", [A, B], 1, 7),
        group("z", [A, C], 1),
        group("w", [D], 1),
      ],
    })
    expect(l.groups.map((g) => g.id)).toEqual(["g1", "g2", "g3"])
    expect(keys(l.groups[1])).toEqual(["report:c"])
    expect(l.groups[0].active).toBe(1)
    expect(sizes(l)).toEqual([34, 33, 33])
  })

  it("normalize keeps every size at least 1", () => {
    const l = normalize({
      groups: [group("a", [A], 1000), group("b", [B], 1)],
    })
    expect(sizes(l)).toEqual([99, 1])
  })
})

describe("fold / apply", () => {
  it("folds 3 to 2 by merging the rightmost group into its neighbour", () => {
    const l = fold(
      {
        groups: [group("g1", [A], 40), group("g2", [B], 30, 0), group("g3", [C], 30)],
      },
      2,
    )
    expect(l.groups).toHaveLength(2)
    expect(keys(l.groups[1])).toEqual(["network:b", "report:c"])
    expect(l.groups[1].active).toBe(0)
    expect(sizes(l)).toEqual([40, 60])
  })

  it("leaves a layout within max alone", () => {
    expect(fold(two, 3)).toEqual(two)
  })

  it("apply folds to max and keeps browser-only flags of tabs on the stage", () => {
    const current = pin(open(EMPTY_LAYOUT, A, undefined, { byAssistant: true }), A, true)
    const l = apply(current, three, 2)
    expect(l.groups).toHaveLength(2)
    expect(l.groups[0].tabs[0]).toMatchObject({
      pinned: true,
      byAssistant: true,
    })
    expect(l.groups[1].tabs[0]).toMatchObject({
      pinned: false,
      byAssistant: false,
    })
  })
})

describe("queries", () => {
  it("lists tabs and finds groups", () => {
    expect(listTabs(three).map((t) => refKey(t.ref))).toEqual(["map:a", "network:b", "report:c"])
    expect(findGroup(three, "g2")?.id).toBe("g2")
    expect(findTabGroup(three, C)?.id).toBe("g3")
    expect(findTabGroup(three, D)).toBeUndefined()
  })

  it("mainGroup is the widest, leftmost on a tie", () => {
    expect(mainGroup(two)?.id).toBe("g1")
    expect(mainGroup(three)?.id).toBe("g1")
    expect(mainGroup(EMPTY_LAYOUT)).toBeUndefined()
  })

  it("mainGroup skips a pinned group, even the widest", () => {
    const l: Layout = {
      groups: [{ ...group("g1", [A], 60), tabs: [tab(A, true)] }, group("g2", [B], 40)],
    }
    expect(mainGroup(l)?.id).toBe("g2")
    expect(sideGroup(l)).toBeUndefined()
  })

  it("mainGroup falls back to the widest when all are pinned", () => {
    const l: Layout = {
      groups: [
        { ...group("g1", [A], 40), tabs: [tab(A, true)] },
        { ...group("g2", [B], 60), tabs: [tab(B, true)] },
      ],
    }
    expect(mainGroup(l)?.id).toBe("g2")
  })

  it("sideGroup is undefined with one group and the widest other otherwise", () => {
    expect(sideGroup(open(EMPTY_LAYOUT, A))).toBeUndefined()
    expect(
      sideGroup({
        groups: [group("g1", [A], 50), group("g2", [B], 20), group("g3", [C], 30)],
      })?.id,
    ).toBe("g3")
  })
})
