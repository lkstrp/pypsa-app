import { describe, expect, it } from "vitest"
import kinds from "@fixtures/stage_surface_kinds.json"
import "../kinds"
import { fromWireSurface } from "./wire"

describe("surface kinds the server names", () => {
  it.each(Object.entries(kinds))("%s is a surface the client accepts", (kind, id) => {
    expect(fromWireSurface({ kind, id }, "p1")).not.toBeNull()
  })
})
