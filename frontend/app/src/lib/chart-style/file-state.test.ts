import { describe, expect, it } from "vitest"
import { fileStateText } from "./file-state"

describe("fileStateText", () => {
  it("says a network is being converted", () => {
    const state = { state: "converting", path: "a.record", detail: "unused" }
    expect(fileStateText(state)).toBe("a.record is being converted")
  })
})
