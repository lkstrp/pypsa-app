import { describe, expect, it } from "vitest"
import { fromTree, parseStoredTree, type TreeNode } from "./legacy"
import { refKey, type SurfaceRef } from "./model"

const t = (id: string) => ({
  ref: { kind: "map", id } as SurfaceRef,
  pinned: false,
  byAssistant: false,
})
const pane = (id: string, ids: string[], active = 0): TreeNode => ({
  type: "pane",
  id,
  tabs: ids.map(t),
  active,
})
const split = (dir: "h" | "v", children: [TreeNode, number][]): TreeNode => ({
  type: "split",
  id: "s",
  dir,
  children: children.map(([node, size]) => ({ node, size })),
})
const keys = (l: ReturnType<typeof fromTree>) =>
  l.groups.map((g) => g.tabs.map((x) => refKey(x.ref)))

describe("fromTree", () => {
  it("turns h(a, v(b, c)) into 2 groups, flattening the nested split in reading order", () => {
    const nested = split("v", [
      [pane("p2", ["b"]), 50],
      [pane("p3", ["c"]), 50],
    ])
    const l = fromTree(
      split("h", [
        [pane("p1", ["a"]), 40],
        [nested, 60],
      ]),
    )
    expect(keys(l)).toEqual([["map:a"], ["map:b", "map:c"]])
    expect(l.groups.map((g) => g.size)).toEqual([40, 60])
  })

  it("turns v(a, b) into one group", () => {
    const l = fromTree(
      split("v", [
        [pane("p1", ["a"]), 50],
        [pane("p2", ["b"]), 50],
      ]),
    )
    expect(keys(l)).toEqual([["map:a", "map:b"]])
    expect(l.groups[0].size).toBe(100)
  })

  it("turns a single pane into one group and keeps its active tab", () => {
    const l = fromTree(pane("p", ["a", "b"], 1))
    expect(l.groups).toHaveLength(1)
    expect(l.groups[0].active).toBe(1)
  })

  it("takes the first pane's active tab of a flattened child", () => {
    const l = fromTree(
      split("v", [
        [pane("p1", ["a", "b"], 1), 50],
        [pane("p2", ["c"]), 50],
      ]),
    )
    expect(l.groups[0].active).toBe(1)
  })

  it("returns a normalized layout: ids numbered, empty panes dropped, sizes summing to 100", () => {
    const l = fromTree(
      split("h", [
        [pane("1", ["a"]), 30],
        [pane("2", []), 30],
        [pane("3", ["c"]), 30],
      ]),
    )
    expect(l.groups.map((g) => g.id)).toEqual(["g1", "g2"])
    expect(l.groups.reduce((n, g) => n + g.size, 0)).toBe(100)
  })

  it("folds a 4-pane h split into 3 groups, the extra one into the third", () => {
    const l = fromTree(
      split("h", [
        [pane("1", ["a"]), 25],
        [pane("2", ["b"]), 25],
        [pane("3", ["c"]), 25],
        [pane("4", ["d"]), 25],
      ]),
    )
    expect(keys(l)).toEqual([["map:a"], ["map:b"], ["map:c", "map:d"]])
    expect(l.groups.map((g) => g.size)).toEqual([25, 25, 50])
  })
})

describe("parseStoredTree", () => {
  it("parses a stored pane", () => {
    const raw = {
      type: "pane",
      id: "p",
      tabs: [{ ref: { kind: "map", id: "a" }, pinned: true }],
      active: 0,
    }
    expect(parseStoredTree(raw)).toEqual({
      type: "pane",
      id: "p",
      tabs: [{ ref: { kind: "map", id: "a" }, pinned: true, byAssistant: false }],
      active: 0,
    })
  })

  it("rejects malformed input", () => {
    expect(parseStoredTree({ type: "pane", id: "p", tabs: "x" })).toBeNull()
    expect(parseStoredTree(null)).toBeNull()
  })
})
