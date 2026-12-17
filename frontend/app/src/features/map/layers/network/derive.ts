/** What the network layer's build and its components share: the tables its frames fill and the selection keys. */
import type { SourceValuesResponse } from "@/lib/api/types"
import { epochOf, frameIndex } from "../../clock/axis"
import type { BuildContext } from "../contract"
import { CHANNELS, type NetworkEncoding } from "./encoding"
import type { MapData, MapGlyphs } from "./glyphs"
import type { Legend } from "./legend"
import type { Channel } from "./model"
import type { NetworkData } from "./type"
import { valuesBranchTable, valuesBusTable } from "./tables"

export const BUS_PREFIX = "bus:"
export const BRANCH_PREFIX = "branch:"

/** What `build` derives and hands its components through `built.detail`. */
export interface NetworkLayerDetail {
  encoding: NetworkEncoding
  glyphs: MapGlyphs
  legend: Legend
  tables: MapData
}

/**
 * The payload frame index at the shown bucket, 0 for a static payload, null while nothing is drawable.
 * A carried payload that misses `shown` falls back to its nearest step.
 */
function frameKey(
  values: SourceValuesResponse,
  shown: number | undefined,
  axis: { datetime: boolean } | null,
): number | null {
  if (values.steps === null) return 0
  if (shown === undefined || !axis) return null
  const exact = frameIndex(values.steps, shown, axis.datetime)
  if (exact !== null) return exact
  let best: number | null = null
  let gap = Infinity
  values.steps.start.forEach((start, k) => {
    const value = axis.datetime ? epochOf(start) : Number(start)
    const d = Math.abs(value - shown)
    if (d < gap) {
      gap = d
      best = k
    }
  })
  return best
}

export function tablesOf(data: NetworkData, ctx: Pick<BuildContext, "frames" | "time">): MapData {
  // Only the datetime flag is read, so skip parsing the whole axis on every build.
  const axis = data.snapshots.horizon === null ? null : { datetime: data.snapshots.datetime }
  const fallback = data.geo.carrier ?? ""
  const table = <T>(
    channel: Channel,
    make: (values: SourceValuesResponse, k: number) => T,
  ): T | undefined => {
    const values = ctx.frames[CHANNELS.indexOf(channel)] as SourceValuesResponse | undefined
    if (!values) return undefined
    const k = frameKey(values, ctx.time?.shown, axis)
    return k === null ? undefined : make(values, k)
  }
  const bus = (values: SourceValuesResponse, k: number) => valuesBusTable(values, k, fallback)
  return {
    busTable: table("size", bus),
    busColorTable: table("buscolor", bus),
    branchTable: table("width", valuesBranchTable),
    branchColorTable: table("branchcolor", valuesBranchTable),
    flowTable: table("flow", valuesBranchTable),
    // A failed values query reaches the layer as its state, not here.
    error: undefined,
  }
}

/** Bus keys of a selection list, and the first selected branch's scene id. */
export function selectionOf(keys: readonly string[]): {
  buses: Set<string>
  branch: string | null
} {
  const buses = new Set<string>()
  let branch: string | null = null
  for (const key of keys) {
    if (key.startsWith(BUS_PREFIX)) buses.add(key.slice(BUS_PREFIX.length))
    else if (key.startsWith(BRANCH_PREFIX) && branch === null)
      branch = key.slice(BRANCH_PREFIX.length)
  }
  return { buses, branch }
}
