import { describe, expect, it } from "vitest"
import { isNumericDtype } from "./dtype"

describe("isNumericDtype", () => {
  it("accepts int, uint and float dtypes", () => {
    for (const d of ["int64", "uint8", "float64"]) expect(isNumericDtype(d)).toBe(true)
  })

  it("rejects other and missing dtypes", () => {
    for (const d of ["object", "bool", "", undefined]) expect(isNumericDtype(d)).toBe(false)
  })
})
