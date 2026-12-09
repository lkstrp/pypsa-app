import { describe, expect, it } from "vitest"
import type { Scene } from "@/components/map"
import { withOpacity } from "./opacity"

describe("withOpacity", () => {
  it("sets alpha on rasters, shapes and points and keeps the pixel buffer", () => {
    const pixels = new Uint8ClampedArray(4)
    const scene = {
      points: [
        {
          id: "p",
          position: [0, 0],
          radiusPx: 4,
          fill: [10, 20, 30],
          wedges: [],
          alpha: 1,
          ring: false,
        },
      ],
      lines: [],
      rasters: [
        {
          id: "r",
          bounds: { west: 0, south: 0, east: 1, north: 1 },
          width: 1,
          height: 1,
          pixels,
          alpha: 1,
        },
      ],
      shapes: [
        {
          id: "s",
          geometry: { type: "Point", coordinates: [0, 0] },
          fill: [10, 20, 30],
          stroke: null,
          widthPx: 1,
          radiusPx: 4,
          alpha: 1,
        },
      ],
      hidden: new Set<string>(),
    } satisfies Scene
    const next = withOpacity(scene, 0.3)
    expect(next.rasters[0]!.alpha).toBe(0.3)
    expect(next.rasters[0]!.pixels).toBe(pixels)
    expect(next.shapes[0]!.alpha).toBe(0.3)
    expect(next.points[0]!.alpha).toBe(0.3)
  })
})
