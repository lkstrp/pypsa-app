import { describe, expect, it } from "vitest"
import {
  HISTORY_LIMIT,
  canRedo,
  canUndo,
  commit,
  createHistory,
  redo,
  replace,
  undo,
} from "./history"

describe("history", () => {
  it("commits, undoes and redoes", () => {
    let h = createHistory(0)
    h = commit(h, 1)
    h = commit(h, 2)
    expect(h).toEqual({ past: [0, 1], present: 2, future: [] })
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
    expect(h).toEqual({ past: [0, 1], present: 9, future: [] })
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
    expect(h.past[0]).toBe(10)
  })
  it("replace changes present without a step", () => {
    let h = commit(createHistory(0), 1)
    h = replace(h, 5)
    expect(h).toEqual({ past: [0], present: 5, future: [] })
    expect(replace(h, 5)).toBe(h)
  })
})
