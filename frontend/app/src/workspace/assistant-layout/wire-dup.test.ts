import { expect, it } from "vitest"
import "../kinds"
import { fromWireLayout } from "./wire"

it("keeps the shown surface when a pane names another surface twice", () => {
  // arrange_stage(tabs=[a, a, b], show=b): the backend emits active=2.
  const a = { kind: "network", id: "a.nc" }
  const b = { kind: "network", id: "b.nc" }
  const { layout } = fromWireLayout({ type: "pane", active: 2, tabs: [a, a, b] }, "p1")
  const root = layout.root
  if (root?.type !== "pane") throw new Error("expected one pane")
  expect(root.tabs[root.active].ref.id).toContain("b.nc")
})
