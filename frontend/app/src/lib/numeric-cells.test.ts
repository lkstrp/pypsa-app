/** The rule that decides which table columns read as numbers, shared by answers and reports. */
import { describe, expect, it } from "vitest"
import { isNumericCell, isNumericColumn } from "./numeric-cells"

describe("isNumericCell", () => {
  it.each(["1,234.5", "-3 %", "12 GW", "€40/MWh", "−0.2"])("accepts %s", (text) => {
    expect(isNumericCell(text)).toBe(true)
  })

  it.each(["Wind", "2030 target"])("rejects %s", (text) => {
    expect(isNumericCell(text)).toBe(false)
  })
})

describe("isNumericColumn", () => {
  it("accepts numbers and empty placeholders when at least one is a number", () => {
    expect(isNumericColumn(["12", "-", "–", "—", "n/a", ""])).toBe(true)
  })

  it("rejects a column with one text cell", () => {
    expect(isNumericColumn(["1", "2", "tbd"])).toBe(false)
  })

  it("rejects a column with no number at all", () => {
    expect(isNumericColumn(["-", "n/a", ""])).toBe(false)
    expect(isNumericColumn([])).toBe(false)
  })
})
