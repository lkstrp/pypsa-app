import { beforeEach, describe, expect, it } from "vitest"
import { IN_USE_MS } from "../layout/assistant"
import { markDirty } from "../close"
import type { Layout } from "../layout/model"
import { refOf } from "../layout/store"
import { seedTabs } from "../layout/test-support"
import { isInUse, markInteraction } from "./in-use"

const P = "p1"
const A = { kind: "network", path: "a", projectId: P } as const
const ref = refOf(A)
const b = { kind: "network", id: "b" }
const other = { kind: "network", id: "zzz" }
const layout: Layout = {
  root: {
    type: "split",
    id: "s1",
    dir: "h",
    children: [
      { node: { type: "pane", id: "x1", active: 0, tabs: [tab(ref), tab(b)] }, size: 50 },
      { node: { type: "pane", id: "x2", active: 0, tabs: [tab(other)] }, size: 50 },
    ],
  },
}
function tab(r: typeof ref) {
  return { ref: r, pinned: false, byAssistant: false }
}

beforeEach(() => seedTabs([A]))

describe("in use", () => {
  it("is in use for IN_USE_MS after an interaction with its pane, then idle", () => {
    markInteraction(P, "x1", 10_000)
    expect(isInUse(P, ref, layout, 10_000 + IN_USE_MS - 1)).toBe(true)
    expect(isInUse(P, ref, layout, 10_000 + IN_USE_MS)).toBe(false)
  })

  it("covers every surface of the touched pane, so a tab just switched to counts", () => {
    markInteraction(P, "x1", 10_000)
    expect(isInUse(P, b, layout, 10_001)).toBe(true)
  })

  it("does not leak to other panes, projects or surfaces off the stage", () => {
    markInteraction(P, "x1", 10_000)
    expect(isInUse(P, other, layout, 10_001)).toBe(false)
    expect(isInUse("p2", ref, layout, 10_001)).toBe(false)
    expect(isInUse(P, { kind: "network", id: "gone" }, layout, 10_001)).toBe(false)
  })

  it("counts a dirty surface as in use at any age", () => {
    markDirty(A)
    expect(isInUse(P, ref, layout, 1e12)).toBe(true)
  })
})
