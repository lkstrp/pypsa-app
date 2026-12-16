import { describe, expect, it } from "vitest"
import type { Layout, Pane, SurfaceRef } from "../layout/model"
import { resolveDrop, type DragSource, type DropTarget } from "./resolve-drop"

const r = (id: string): SurfaceRef => ({ kind: "map", id })
const pane = (id: string, ...ids: string[]): Pane => ({
  type: "pane",
  id,
  tabs: ids.map((i) => ({ ref: r(i), pinned: false, byAssistant: false })),
  active: 0,
})
/** One horizontal split `s1` over the panes, evenly sized. */
const build = (...panes: Pane[]): Layout => ({
  root:
    panes.length === 1
      ? panes[0]
      : {
          type: "split",
          id: "s1",
          dir: "h",
          children: panes.map((node) => ({ node, size: 100 / panes.length })),
        },
})
const src = (id: string): DragSource => ({ type: "pill", ref: r(id) })
const pill = (paneId: string, index: number): DropTarget => ({ type: "pill", paneId, index })

describe("resolveDrop onto a pill", () => {
  const layout = build(pane("p1", "a", "b", "c"))
  it("moves back and forward with the removal shift", () => {
    expect(resolveDrop(layout, src("c"), pill("p1", 0), "left")).toEqual({
      op: "move",
      ref: r("c"),
      paneId: "p1",
      index: 0,
    })
    expect(resolveDrop(layout, src("a"), pill("p1", 2), "right")).toEqual({
      op: "move",
      ref: r("a"),
      paneId: "p1",
      index: 2,
    })
  })
  it("returns null when the tab would stay put", () => {
    expect(resolveDrop(layout, src("b"), pill("p1", 1), "left")).toBeNull()
    expect(resolveDrop(layout, src("b"), pill("p1", 0), "right")).toBeNull()
  })
})

describe("resolveDrop onto a pane", () => {
  const layout = build(pane("p1", "a", "b"), pane("p2", "c"))
  it("tail and center move to the end of another pane", () => {
    expect(resolveDrop(layout, src("a"), { type: "center", paneId: "p2" }, null)).toEqual({
      op: "move",
      ref: r("a"),
      paneId: "p2",
      index: 1,
    })
    expect(resolveDrop(layout, src("a"), { type: "tail", paneId: "p2" }, null)).toMatchObject({
      op: "move",
      paneId: "p2",
      index: 1,
    })
  })
  it("center of the own pane moves to the end unless already last", () => {
    expect(resolveDrop(layout, src("a"), { type: "center", paneId: "p1" }, null)).toMatchObject({
      op: "move",
      paneId: "p1",
      index: 1,
    })
    expect(resolveDrop(layout, src("b"), { type: "center", paneId: "p1" }, null)).toBeNull()
  })
  it("an edge splits the pane", () => {
    expect(
      resolveDrop(layout, src("a"), { type: "edge", paneId: "p2", edge: "bottom" }, null),
    ).toEqual({ op: "split", ref: r("a"), paneId: "p2", edge: "bottom" })
  })
  it("a sole tab dropped on its own edge does nothing", () => {
    expect(
      resolveDrop(layout, src("c"), { type: "edge", paneId: "p2", edge: "left" }, null),
    ).toBeNull()
  })
})

describe("resolveDrop onto a gap", () => {
  const layout = build(pane("p1", "a", "b"), pane("p2", "c"))
  it("inserts at the gap", () => {
    expect(resolveDrop(layout, src("a"), { type: "gap", splitId: "s1", index: 1 }, null)).toEqual({
      op: "gap",
      ref: r("a"),
      splitId: "s1",
      index: 1,
    })
  })

  it("a sole tab dropped on a gap beside its own pane does nothing", () => {
    const gap = (index: number): DropTarget => ({ type: "gap", splitId: "s1", index })
    expect(resolveDrop(layout, src("c"), gap(1), null)).toBeNull()
    expect(resolveDrop(layout, src("c"), gap(2), null)).toBeNull()
    expect(resolveDrop(layout, src("c"), gap(0), null)).toMatchObject({ op: "gap", index: 0 })
  })
})

describe("four-pane cap", () => {
  const full = build(pane("p1", "a", "b"), pane("p2", "c"), pane("p3", "d"), pane("p4", "e"))
  it("is full", () => {
    expect(full.root).not.toBeNull()
  })
  it("refuses an edge or gap drop that would make a fifth pane", () => {
    expect(
      resolveDrop(full, src("a"), { type: "edge", paneId: "p2", edge: "left" }, null),
    ).toBeNull()
    expect(resolveDrop(full, src("a"), { type: "gap", splitId: "s1", index: 0 }, null)).toBeNull()
  })
  it("allows it when the source pane disappears", () => {
    expect(
      resolveDrop(full, src("c"), { type: "edge", paneId: "p1", edge: "top" }, null),
    ).toMatchObject({ op: "split" })
  })
})

describe("resolveDrop with a library entry", () => {
  const entry = (id: string): DragSource => ({
    type: "entry",
    ref: r(id),
    desc: { kind: "map", projectId: "A" } as never,
  })
  const layout = build(pane("p1", "a", "b"), pane("p2", "c"))
  const full = build(pane("p1", "a", "b"), pane("p2", "c"), pane("p3", "d"), pane("p4", "e"))

  it("resolves an entry already on the stage like a pill", () => {
    expect(resolveDrop(layout, entry("a"), pill("p2", 0), "left")).toEqual(
      resolveDrop(layout, src("a"), pill("p2", 0), "left"),
    )
    expect(
      resolveDrop(layout, entry("a"), { type: "edge", paneId: "p2", edge: "top" }, null),
    ).toEqual({ op: "split", ref: r("a"), paneId: "p2", edge: "top" })
  })
  it("opens an off-stage entry at the pill, tail or centre position", () => {
    expect(resolveDrop(layout, entry("x"), pill("p1", 1), "right")).toEqual({
      op: "open",
      ref: r("x"),
      paneId: "p1",
      index: 2,
    })
    expect(resolveDrop(layout, entry("x"), { type: "tail", paneId: "p2" }, null)).toMatchObject({
      op: "open",
      paneId: "p2",
      index: 1,
    })
    expect(resolveDrop(layout, entry("x"), { type: "center", paneId: "p1" }, null)).toMatchObject({
      op: "open",
      paneId: "p1",
      index: 2,
    })
  })
  it("splits on an edge, falling back to a tab at the cap", () => {
    const edge: DropTarget = { type: "edge", paneId: "p2", edge: "left" }
    expect(resolveDrop(layout, entry("x"), edge, null)).toEqual({
      op: "openSplit",
      ref: r("x"),
      paneId: "p2",
      edge: "left",
    })
    expect(resolveDrop(full, entry("x"), edge, null)).toEqual({
      op: "open",
      ref: r("x"),
      paneId: "p2",
      index: 1,
    })
  })
  it("opens a new pane at a gap, or nothing at the cap", () => {
    const gap: DropTarget = { type: "gap", splitId: "s1", index: 1 }
    expect(resolveDrop(layout, entry("x"), gap, null)).toEqual({
      op: "openGap",
      ref: r("x"),
      splitId: "s1",
      index: 1,
    })
    expect(resolveDrop(full, entry("x"), gap, null)).toBeNull()
  })
  it("opens as the first tab on the empty stage", () => {
    const empty: Layout = { root: null }
    const expected = { op: "open", ref: r("x"), paneId: null, index: 0 }
    expect(resolveDrop(empty, entry("x"), { type: "stage" }, null)).toEqual(expected)
    expect(resolveDrop(empty, entry("x"), { type: "center", paneId: "p1" }, null)).toEqual(expected)
  })
  it("opens into the tabless pane left after the last tab closes", () => {
    const tabless = build(pane("p1"))
    expect(resolveDrop(tabless, entry("x"), { type: "stage" }, null)).toEqual({
      op: "open",
      ref: r("x"),
      paneId: null,
      index: 0,
    })
  })
  it("ignores a pill dragged onto the empty stage", () => {
    expect(resolveDrop({ root: null }, src("a"), { type: "stage" }, null)).toBeNull()
  })
})
