import { describe, expect, it } from "vitest"
import type { WalkStep } from "@/lib/api/queries"
import { SESSION_WALK } from "@/test/query-harness"
import { buildScale } from "./scale"

const step = (opened_at: string, closed_at: string | null): WalkStep => ({ ...SESSION_WALK.steps[0], opened_at, closed_at })

describe("buildScale", () => {
  it("spaces neighbouring times by 56 + 40 * log2(1 + minutes) and ends one 56 px interval past the last", () => {
    const scale = buildScale([
      step("2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"),
      step("2026-01-01T00:04:00Z", null),
    ])
    const start = scale.x("2026-01-01T00:00:00Z")
    expect(scale.x("2026-01-01T00:01:00Z") - start).toBe(96)
    expect(scale.x("2026-01-01T00:04:00Z") - start).toBe(96 + 136)
    expect(scale.end - scale.x("2026-01-01T00:04:00Z")).toBe(56)
  })

  it("keeps the order and caps a gap of days at 200 px", () => {
    const scale = buildScale([
      step("2026-01-05T00:00:00Z", null),
      step("2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z"),
    ])
    const [a, b, c] = ["2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z", "2026-01-05T00:00:00Z"].map(scale.x)
    expect(a).toBeLessThan(b)
    expect(c - b).toBeCloseTo(200)
  })
})
