import { describe, expect, it } from "vitest"
import type { SourceValuesResponse } from "@/lib/api/types"
import { tablesOf } from "./derive"
import type { NetworkData } from "./type"

/** The first 48-snapshot window's values payload, one member whose value is its position. */
function block0(start: (k: number) => string): SourceValuesResponse {
  return {
    unit: "MW",
    signed: false,
    time_varying: true,
    members: ["A"],
    component: null,
    carrier: null,
    steps: { start: Array.from({ length: 48 }, (_, k) => start(k)), weight: Array(48).fill(1) },
    values: Array.from({ length: 48 }, (_, k) => [k]),
  }
}

const dataOf = (datetime: boolean) =>
  ({ snapshots: { horizon: {}, datetime }, geo: { carrier: "AC" } }) as unknown as NetworkData

describe("tablesOf", () => {
  it("keeps a drawable bus table when playback moves past the retained window", () => {
    const HOUR = 3_600_000
    const t0 = Date.UTC(2030, 0, 1)
    const frames = [block0((k) => new Date(t0 + k * HOUR).toISOString())]
    const data = dataOf(true)
    const at = (k: number) => tablesOf(data, { frames, time: { shown: t0 + k * HOUR } as never })
    expect(at(47).busTable?.value).toEqual([47])
    expect(at(48).busTable).toBeDefined()
  })

  it("does the same on an index axis", () => {
    const frames = [block0(String)]
    const data = dataOf(false)
    expect(tablesOf(data, { frames, time: { shown: 47 } as never }).busTable?.value).toEqual([47])
    expect(tablesOf(data, { frames, time: { shown: 48 } as never }).busTable).toBeDefined()
  })
})
