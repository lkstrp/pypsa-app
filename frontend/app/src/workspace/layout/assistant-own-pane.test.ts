import { describe, expect, it } from "vitest"
import "../kinds"
import { replayAdds } from "./assistant"
import type { Pane, SurfaceRef } from "./model"

const ref = (id: string): SurfaceRef => ({ kind: "network", id })
const pane = (id: string, tabs: string[], active = 0): Pane => ({
  type: "pane",
  id,
  tabs: tabs.map((t) => ({ ref: ref(t), pinned: false, byAssistant: false })),
  active,
})

describe("replayAdds", () => {
  it("holds splitting a shown in-use surface out of its own pane", () => {
    // show_on_stage(r, beside, of=n) with p1 = [r shown, n]: the wire anchor is r itself.
    const present = { root: pane("p1", ["r", "n"]) }
    const out = replayAdds(present, [{ surface: ref("r"), edge: "right", anchor: ref("r") }], {
      inUse: (r) => r.id === "r",
      lastPaneId: null,
    })
    expect(out).toEqual({ held: [ref("r")] })
  })
})
