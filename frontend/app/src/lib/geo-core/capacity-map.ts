/** A capacity map's pies: totals, sizes, carriers and the frame the buses call for. */
import { pieBbox, pieRadius, type Bbox, type GeoPayload } from "@/lib/chart-style"

export interface CapacityMapEncoding {
  totals: number[]
  /** The largest pie's total; zero or less when no bus has capacity. */
  largest: number
  /** Each pie's radius in px against the largest. */
  radii: number[]
  /** Every carrier once, in first-seen order. */
  carriers: string[]
  /** The buses' extent with a margin. */
  bbox: Bbox
}

export function encodeCapacityMap(pies: GeoPayload["data"]["pies"]): CapacityMapEncoding {
  const totals = pies.map((pie) => pie.slices.reduce((sum, slice) => sum + slice.value, 0))
  const largest = Math.max(...totals)
  return {
    totals,
    largest,
    radii: totals.map((total) => pieRadius(total, largest)),
    carriers: [...new Set(pies.flatMap((pie) => pie.slices.map((slice) => slice.carrier)))],
    bbox: pieBbox(pies),
  }
}
