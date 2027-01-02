/**
 * components_count is an untyped bag that has to be coerced exactly once. The
 * column grouping is covered through the rendered table in TablesView.test.tsx.
 */
import { describe, expect, it } from "vitest"
import { componentCounts, groupColumns } from "./components"

describe("groupColumns", () => {
  it("leaves out a group without columns", () => {
    expect(groupColumns(["bus", "x"], { bus: { group: "input" }, x: { group: "input" } })).toEqual([
      ["Inputs", ["bus", "x"]],
    ])
  })
})

describe("componentCounts", () => {
  it("distinguishes 'not loaded yet' from 'no components'", () => {
    expect(componentCounts(undefined)).toBeUndefined()
    expect(componentCounts(null)).toBeUndefined()
    expect(componentCounts({})).toEqual({})
  })

  it("coerces the schema's unknown values to numbers", () => {
    expect(componentCounts({ Bus: 3, Line: "7" })).toEqual({ Bus: 3, Line: 7 })
  })

  it("reads an uncountable value as zero rather than NaN", () => {
    expect(componentCounts({ Bus: null, Line: "many" })).toEqual({ Bus: 0, Line: 0 })
  })
})
