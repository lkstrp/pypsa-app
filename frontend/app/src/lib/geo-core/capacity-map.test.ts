import { describe, expect, it } from "vitest"
import { PIE_MAX_RADIUS_PX, pieBbox, pieRadius, type GeoPayload } from "@/lib/chart-style"
import { encodeCapacityMap } from "./capacity-map"

const pies: GeoPayload["data"]["pies"] = [
  {
    bus: "a",
    lon: 1,
    lat: 50,
    slices: [
      { carrier: "wind", value: 3 },
      { carrier: "solar", value: 1 },
    ],
  },
  {
    bus: "b",
    lon: 2,
    lat: 51,
    slices: [
      { carrier: "gas", value: 1 },
      { carrier: "wind", value: 0 },
    ],
  },
]

describe("encodeCapacityMap", () => {
  const enc = encodeCapacityMap(pies)

  it("totals each pie and sizes it against the largest", () => {
    expect(enc.totals).toEqual([4, 1])
    expect(enc.largest).toBe(4)
    expect(enc.radii).toEqual([PIE_MAX_RADIUS_PX, pieRadius(1, 4)])
  })

  it("lists each carrier once in first-seen order", () => {
    expect(enc.carriers).toEqual(["wind", "solar", "gas"])
  })

  it("frames the buses", () => {
    expect(enc.bbox).toEqual(pieBbox(pies))
  })

  it("reports a largest of zero for pies without capacity, leaving the refusal to the caller", () => {
    const empty = encodeCapacityMap([{ ...pies[0]!, slices: [] }])
    expect(empty.largest).toBe(0)
  })
})
