import { describe, expect, it } from "vitest"
import type { Group, Layout, SurfaceRef } from "../layout/model"
import { resolveDrop, type DragSource, type DropTarget } from "./resolve-drop"

const r = (id: string): SurfaceRef => ({ kind: "map", id })
const group = (id: string, ...ids: string[]): Group => ({
  id,
  tabs: ids.map((i) => ({ ref: r(i), pinned: false, byAssistant: false })),
  active: 0,
  size: 0,
})
const build = (...groups: Group[]): Layout => ({ groups })
const src = (id: string): DragSource => ({ type: "pill", ref: r(id) })
const pill = (groupId: string, index: number): DropTarget => ({ type: "pill", groupId, index })
const edge = (side: "left" | "right"): DropTarget => ({ type: "edge", side })

describe("resolveDrop onto a pill", () => {
  const layout = build(group("g1", "a", "b", "c"))
  it("moves back and forward with the removal shift", () => {
    expect(resolveDrop(layout, src("c"), pill("g1", 0), 3, "left")).toEqual({
      op: "move",
      ref: r("c"),
      groupId: "g1",
      index: 0,
    })
    expect(resolveDrop(layout, src("a"), pill("g1", 2), 3, "right")).toEqual({
      op: "move",
      ref: r("a"),
      groupId: "g1",
      index: 2,
    })
  })
  it("returns null when the tab would stay put", () => {
    expect(resolveDrop(layout, src("b"), pill("g1", 1), 3, "left")).toBeNull()
    expect(resolveDrop(layout, src("b"), pill("g1", 0), 3, "right")).toBeNull()
  })
  it("moves across groups to the pill's side", () => {
    const two = build(group("g1", "a"), group("g2", "b", "c"))
    expect(resolveDrop(two, src("a"), pill("g2", 1), 3, "right")).toEqual({
      op: "move",
      ref: r("a"),
      groupId: "g2",
      index: 2,
    })
  })
})

describe("resolveDrop onto a group", () => {
  const layout = build(group("g1", "a", "b"), group("g2", "c"))
  it("tail and center move to the end of another group", () => {
    const expected = { op: "move", ref: r("a"), groupId: "g2", index: 1 }
    expect(resolveDrop(layout, src("a"), { type: "center", groupId: "g2" }, 3)).toEqual(expected)
    expect(resolveDrop(layout, src("a"), { type: "tail", groupId: "g2" }, 3)).toEqual(expected)
  })
  it("center of the own group moves to the end unless already last", () => {
    expect(resolveDrop(layout, src("a"), { type: "center", groupId: "g1" }, 3)).toMatchObject({
      op: "move",
      index: 1,
    })
    expect(resolveDrop(layout, src("b"), { type: "center", groupId: "g1" }, 3)).toBeNull()
  })
  it("a missing group resolves to nothing", () => {
    expect(resolveDrop(layout, src("a"), { type: "tail", groupId: "g9" }, 3)).toBeNull()
  })
})

describe("resolveDrop onto a workspace edge", () => {
  const layout = build(group("g1", "a", "b"), group("g2", "c"))
  it("creates a group on that side", () => {
    expect(resolveDrop(layout, src("a"), edge("right"), 3)).toEqual({
      op: "newGroup",
      ref: r("a"),
      side: "right",
    })
  })
  it("a sole tab on its own edge does nothing, but crosses to the other edge", () => {
    expect(resolveDrop(layout, src("c"), edge("right"), 3)).toBeNull()
    expect(resolveDrop(layout, src("c"), edge("left"), 3)).toMatchObject({ op: "newGroup" })
    expect(resolveDrop(build(group("g1", "a")), src("a"), edge("left"), 3)).toBeNull()
  })
  it("is refused at the cap unless the source group disappears", () => {
    const full = build(group("g1", "a", "b"), group("g2", "c"), group("g3", "d"))
    expect(resolveDrop(full, src("a"), edge("left"), 3)).toBeNull()
    expect(resolveDrop(full, src("c"), edge("left"), 3)).toMatchObject({ op: "newGroup" })
    expect(resolveDrop(layout, src("a"), edge("left"), 2)).toBeNull()
  })
})

describe("resolveDrop with a library entry", () => {
  const desc = { kind: "map", projectId: "A" } as never
  const entry = (id: string): DragSource => ({ type: "entry", ref: r(id), desc })
  const layout = build(group("g1", "a", "b"), group("g2", "c"))

  it("resolves an entry already on the stage like a pill", () => {
    expect(resolveDrop(layout, entry("a"), pill("g2", 0), 3, "left")).toEqual(
      resolveDrop(layout, src("a"), pill("g2", 0), 3, "left"),
    )
  })
  it("opens an off-stage entry at the pill, tail or centre position", () => {
    expect(resolveDrop(layout, entry("x"), pill("g1", 1), 3, "right")).toEqual({
      op: "open",
      ref: r("x"),
      groupId: "g1",
      index: 2,
    })
    expect(resolveDrop(layout, entry("x"), { type: "tail", groupId: "g2" }, 3)).toMatchObject({
      op: "open",
      groupId: "g2",
      index: 1,
    })
    expect(resolveDrop(layout, entry("x"), { type: "center", groupId: "g1" }, 3)).toMatchObject({
      op: "open",
      groupId: "g1",
      index: 2,
    })
  })
  it("creates a group on an edge with the descriptor, and refuses it at the cap", () => {
    expect(resolveDrop(layout, entry("x"), edge("left"), 3)).toEqual({
      op: "newGroup",
      ref: r("x"),
      side: "left",
      desc,
    })
    expect(resolveDrop(layout, entry("x"), edge("left"), 2)).toBeNull()
  })
  it("opens as the first tab on the empty stage", () => {
    const expected = { op: "open", ref: r("x"), groupId: null, index: 0 }
    expect(resolveDrop({ groups: [] }, entry("x"), { type: "stage" }, 3)).toEqual(expected)
    expect(resolveDrop({ groups: [] }, entry("x"), { type: "center", groupId: "g1" }, 3)).toEqual(
      expected,
    )
  })
  it("ignores a pill dragged onto the empty stage", () => {
    expect(resolveDrop({ groups: [] }, src("a"), { type: "stage" }, 3)).toBeNull()
  })
})
