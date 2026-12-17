/** The encoding a network layer's params resolve to against the source catalog. */
import { parseColormap, type Colormap } from "@/lib/chart-style"
import type { MapSourcesResponse } from "@/lib/api/types"
import {
  anyTimeVarying,
  flowEntry,
  pieApplicable,
  resolveChannel,
  resolveFlow,
  splitApplicable,
  type Channel,
  type ChannelResolution,
} from "./model"
import type { NetworkParams } from "./params"

/** The colormap an empty, stale or junk field resolves to. */
const DEFAULT_COLORMAP: Colormap = "viridis"

export interface NetworkEncoding {
  resolutions: Record<Channel, ChannelResolution>
  pie: boolean
  split: boolean
  scale: number
  grouped: boolean
  mono: boolean
  splitActive: boolean
  busColormap: Colormap
  branchColormap: Colormap
  /** Some active channel varies in time. */
  timeVarying: boolean
  /** The catalog lists `transmission`, i.e. the network is solved. */
  flowAvailable: boolean
  flowOn: boolean
}

export const CHANNELS: readonly Channel[] = ["size", "buscolor", "width", "branchcolor", "flow"]

export function encodingOf(
  params: NetworkParams,
  sources: MapSourcesResponse | undefined,
): NetworkEncoding {
  const flowAvailable = flowEntry(sources) !== undefined
  const flowOn = flowAvailable && params.flow
  const resolutions: Record<Channel, ChannelResolution> = {
    size: resolveChannel(sources, "size", params.size),
    buscolor: resolveChannel(sources, "buscolor", params.busColor),
    width: resolveChannel(sources, "width", params.width),
    branchcolor: resolveChannel(sources, "branchcolor", params.branchColor),
    flow: resolveFlow(sources, flowOn),
  }
  const grouped = pieApplicable(resolutions.size) && params.pie
  return {
    resolutions,
    pie: params.pie,
    split: params.split,
    scale: params.scale || 1,
    grouped,
    mono: resolutions.size.state === "active" && !grouped,
    splitActive: params.split && splitApplicable(resolutions.size),
    busColormap: parseColormap(params.busCmap) ?? DEFAULT_COLORMAP,
    branchColormap: parseColormap(params.branchCmap) ?? DEFAULT_COLORMAP,
    timeVarying: anyTimeVarying(CHANNELS.map((c) => resolutions[c])),
    flowAvailable,
    flowOn,
  }
}
