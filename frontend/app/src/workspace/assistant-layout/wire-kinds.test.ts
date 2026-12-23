import { describe, expect, it } from "vitest"
import kinds from "@fixtures/stage_surface_kinds.json"
import sections from "@fixtures/stage_sections.json"
import { KINDS, allFields } from "../kinds"
import type { TabKind } from "../types"
import { fromWireSurface } from "./wire"

describe("surface kinds the server names", () => {
  it.each(Object.entries(kinds))("%s is a surface the client accepts", (kind, id) => {
    expect(fromWireSurface({ kind, id }, "p1")).not.toBeNull()
  })
})

describe("sections the server names", () => {
  const kindOf = (id: string) => (KINDS as Record<string, unknown>)[id] as TabKind

  it.each(Object.entries(sections))("%s declares the sections %j", (kind, ids) => {
    expect(kindOf(kind).sections.map((s) => s.id)).toEqual(ids)
  })

  it("has an item field on exactly those kinds", () => {
    const withItem = Object.keys(KINDS).filter((id) =>
      allFields(kindOf(id)).some((f) => f.name === "item"),
    )
    expect(withItem.sort()).toEqual(Object.keys(sections).sort())
  })
})
