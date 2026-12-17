import { describe, expect, it } from "vitest"
import { pathSegment } from "./segment"

describe("pathSegment", () => {
  it.each(["abc", "batch-1", "a.b_c:d", "0", "A".repeat(128), "2026-01-01T00:00:00Z", "x+a+confirm"])("accepts %s", (raw) => {
    expect(pathSegment(raw)).toBe(raw)
  })

  it.each(["", ".", "..", "../x", "a/b", "a b", "a%2Fb", "-lead", ".hidden", "a?b", "a#b", "a\\b", "A".repeat(129)])(
    "rejects %j",
    (raw) => {
      expect(pathSegment(raw)).toBeNull()
    },
  )

  it("rejects a missing value", () => {
    expect(pathSegment(undefined)).toBeNull()
  })
})
