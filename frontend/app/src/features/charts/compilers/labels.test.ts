import { describe, expect, it } from "vitest"
import { wrapLabel } from "./labels"

/** A room holding `glyphs` characters at 10 px, 5.5 px each. */
const roomFor = (glyphs: number) => glyphs * 5.5 + 0.1

describe("wrapLabel", () => {
  it("cuts a 500,000-character word within budget", () => {
    const start = performance.now()
    const lines = wrapLabel(`short ${"x".repeat(500_000)}`, roomFor(10), 2, 10).split("\n")
    expect(performance.now() - start).toBeLessThan(1500)
    expect(lines).toEqual(["short", `${"x".repeat(9)}…`])
  })

  it("steps back rather than halve an emoji at the cut", () => {
    expect(wrapLabel("abc😀defgh", roomFor(5), 1, 10)).toBe("abc…")
  })

  it("keeps a whole emoji when the cut leaves nothing else", () => {
    expect(wrapLabel("😀abcdefgh", roomFor(2), 1, 10)).toBe("😀…")
  })
})
