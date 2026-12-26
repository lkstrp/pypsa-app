import { describe, expect, it } from "vitest"
import { safeNext } from "./next"

describe("safeNext", () => {
  it("keeps same-origin paths", () => {
    expect(safeNext("/networks/abc?component=Bus")).toBe("/networks/abc?component=Bus")
  })

  it("keeps the hash", () => {
    expect(safeNext("/networks?x=1#row")).toBe("/networks?x=1#row")
  })

  it("rejects off-site targets", () => {
    expect(safeNext("https://evil.com")).toBe("/")
    expect(safeNext("//evil.com")).toBe("/")
    expect(safeNext("javascript:alert(1)")).toBe("/")
  })

  // The URL parser normalizes a backslash to a slash for special schemes, so
  // these are protocol-relative despite the leading "/".
  it("rejects backslash-smuggled origins", () => {
    expect(safeNext("/\\evil.com")).toBe("/")
    expect(safeNext("/\\\\evil.com")).toBe("/")
    expect(safeNext("\\/evil.com")).toBe("/")
  })

  it("rejects origins smuggled behind dot segments", () => {
    for (const next of [
      "/..//evil.com/x",
      "/.//evil.com/x",
      "/a/..//evil.com/x",
      "/%2e%2e//evil.com/x",
      "/..\\\\evil.com/x",
      `${window.location.origin}//evil.com/x`,
    ]) {
      expect(safeNext(next), next).toBe("/")
    }
  })

  it("keeps an absolute same-origin URL as a path", () => {
    expect(safeNext(`${window.location.origin}/runs`)).toBe("/runs")
  })

  it("falls back when absent", () => {
    expect(safeNext(null)).toBe("/")
    expect(safeNext("")).toBe("/")
  })
})
