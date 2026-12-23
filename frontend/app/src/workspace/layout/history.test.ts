import { describe, expect, it } from "vitest"
import {
  HISTORY_LIMIT,
  canRedo,
  canUndo,
  commit,
  createHistory,
  dropTurn,
  mapAfterTurn,
  markTurn,
  topTurn,
  redo,
  replace,
  undo,
  type History,
} from "./history"

const T1 = { sessionId: "s", messageId: "m1" }
const T2 = { sessionId: "s", messageId: "m2" }

describe("history", () => {
  it("commits, undoes and redoes", () => {
    let h = createHistory(0)
    h = commit(h, 1)
    h = commit(h, 2)
    expect(h.past).toEqual([
      { kind: "state", value: 0 },
      { kind: "state", value: 1 },
    ])
    h = undo(h)
    expect(h.present).toBe(1)
    expect(canRedo(h)).toBe(true)
    h = undo(h)
    expect(canUndo(h)).toBe(false)
    h = redo(h)
    expect(h.present).toBe(1)
    h = redo(h)
    expect(h.present).toBe(2)
    expect(canRedo(h)).toBe(false)
  })
  it("clears the future on commit", () => {
    let h = commit(commit(createHistory(0), 1), 2)
    h = undo(h)
    h = commit(h, 9)
    expect(h).toEqual({
      past: [
        { kind: "state", value: 0 },
        { kind: "state", value: 1 },
      ],
      present: 9,
      future: [],
    })
  })
  it("skips unchanged commits", () => {
    const h = createHistory(0)
    expect(commit(h, 0)).toBe(h)
  })
  it("is a no-op at the ends", () => {
    const h = createHistory(0)
    expect(undo(h)).toBe(h)
    expect(redo(h)).toBe(h)
  })
  it("caps the past", () => {
    let h = createHistory(0)
    for (let i = 1; i <= HISTORY_LIMIT + 10; i++) h = commit(h, i)
    expect(h.past).toHaveLength(HISTORY_LIMIT)
    expect(h.past[0]).toEqual({ kind: "state", value: 10 })
  })
  it("replace changes present without a step", () => {
    let h = commit(createHistory(0), 1)
    h = replace(h, 5)
    expect(h).toEqual({
      past: [{ kind: "state", value: 0 }],
      present: 5,
      future: [],
    })
    expect(replace(h, 5)).toBe(h)
  })
  it("keeps a turn mark in the past, once per message, and clears the future", () => {
    let h = undo(commit(createHistory(0), 1))
    expect(canRedo(h)).toBe(true)
    h = markTurn(h, T1)
    expect(h.past).toEqual([{ kind: "turn", turn: T1 }])
    expect(canRedo(h)).toBe(false)
    expect(topTurn(h)).toEqual(T1)
    expect(canUndo(h)).toBe(true)
    expect(markTurn(h, T1)).toBe(h)
  })
  it("undo leaves a turn on top alone and redo never brings one back", () => {
    let h = markTurn(commit(createHistory(0), 1), T1)
    expect(undo(h)).toBe(h)
    h = commit(h, 2)
    expect(topTurn(h)).toBeNull()
    h = undo(h)
    expect(h.present).toBe(1)
    expect(topTurn(h)).toEqual(T1)
    expect(redo(h).present).toBe(2)
  })
  it("drops a turn mark, clearing the future only when it was the top", () => {
    let h = markTurn(markTurn(createHistory(0), T1), T2)
    expect(dropTurn(h, "m2").past).toEqual([{ kind: "turn", turn: T1 }])
    const under = dropTurn(commit(h, 1), "m1")
    expect(under.past.map((e) => e.kind)).toEqual(["turn", "state"])
    h = { ...h, future: [{ value: 9 }] }
    expect(dropTurn(h, "m1").future).toEqual([{ value: 9 }])
    expect(dropTurn(h, "m2").future).toEqual([])
    expect(dropTurn(h, "nope")).toBe(h)
  })
  it("keeps the section switches of a step above a dropped or mapped turn", () => {
    const switches = [{ ref: { kind: "network", id: "a.nc" }, before: {}, after: {} }] as never
    const h: History<number> = {
      ...markTurn(createHistory(0), T1),
      past: [
        { kind: "turn" as const, turn: T1 },
        { kind: "state" as const, value: 1, switches },
      ],
      present: 2,
    }
    expect(dropTurn(h, "m1", (v) => v + 10).past).toEqual([{ kind: "state", value: 11, switches }])
    expect(mapAfterTurn(h, "m1", (v) => v + 10).past[1]).toEqual({
      kind: "state",
      value: 11,
      switches,
    })
  })
})
