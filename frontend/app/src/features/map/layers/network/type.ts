/** The network layer type: one PyPSA network as bus glyphs and branch lines. */
import { boundsOf, type Bounds, type LngLat, type ScenePick } from "@/components/map"
import { skipToken } from "@tanstack/react-query"
import {
  cacheOf,
  componentDataQuery,
  mapGeoQuery,
  mapSnapshotsQuery,
  networkMapSourcesQuery,
  mapValuesQuery,
  networkDetailQuery,
} from "@/lib/api/queries"
import type {
  MapGeoResponse,
  MapSnapshotsResponse,
  MapSourcesResponse,
  SourceValuesResponse,
} from "@/lib/api/types"
import { isNotFound } from "@/lib/api/errors"
import { buildCarrierMap, carrierColor, carrierName } from "@/lib/registry/carriers"
import { axisOf } from "../../clock/axis"
import type {
  BuildContext,
  BuiltLayer,
  FrameContext,
  FrameQuery,
  LayerLoad,
  LayerType,
} from "../contract"
import type { LayerLegend } from "../presentation"
import { networkSource } from "../source"
import { CHANNELS, encodingOf } from "./encoding"
import { formatValue } from "./format"
import { buildGlyphs } from "./glyphs"
import { buildLegend } from "./legend"
import { channelTarget } from "./model"
import { networkParams, type NetworkParams } from "./params"
import { buildScene } from "./scene"
import { NetworkControls } from "./Controls"
import { NetworkHover, NetworkInspector, NetworkLegend } from "./views"
import { branchKeyOf, click, parseBranch, resolvePick, searchHits } from "./selection"
import { BRANCH_PREFIX, BUS_PREFIX, selectionOf, tablesOf, type NetworkLayerDetail } from "./derive"

export { type NetworkParams }

/** What `frames` needs to address the network's values endpoints. */
interface NetworkQuery {
  projectId: string
  path: string
  /** The record version the geometry was read from, so values never pair with another version's geometry. */
  version: string | null
  carrier: string
}

export interface NetworkData {
  geo: MapGeoResponse
  sources: MapSourcesResponse
  snapshots: MapSnapshotsResponse
  carriers: {
    colorFor(carrier: string, isDark: boolean): string
    nameFor(carrier: string): string
  }
  query: NetworkQuery
}

/** One frame slot per channel, in `CHANNELS` order: `build` finds a channel's values at its index. */
function frames(
  data: NetworkData,
  params: NetworkParams,
  ctx: FrameContext,
): FrameQuery<SourceValuesResponse>[] {
  const enc = encodingOf(params, data.sources)
  const { projectId, path, version, carrier } = data.query
  return CHANNELS.map((channel) => {
    const res = enc.resolutions[channel]
    if (res.state !== "active") {
      // An inactive channel keeps its slot with a query that never runs.
      return {
        queryKey: ["map-values-off", channel],
        queryFn: skipToken,
        enabled: false,
      } as FrameQuery<SourceValuesResponse>
    }
    const target = channelTarget(channel)
    const varying = res.entry.time_varying
    const step = varying ? (ctx.time?.request.step ?? "all") : undefined
    const window = varying ? (ctx.time?.request.window ?? null) : null
    const useCarrier = res.entry.kind === "statistic" ? carrier || undefined : undefined
    return {
      ...mapValuesQuery(
        {
          projectId,
          path,
          version,
          carrier: useCarrier,
          target,
          source: { ref: res.entry.ref, kind: res.entry.kind },
          step,
          window,
        },
        target,
        step,
        window,
      ),
      // A step change drops the retained frame, a window move keeps it.
      binding: JSON.stringify([
        channel,
        res.entry.kind,
        res.entry.ref,
        useCarrier ?? "",
        varying,
        ctx.time?.request.step ?? "all",
      ]),
    } as FrameQuery<SourceValuesResponse>
  })
}

function legendOf(legend: ReturnType<typeof buildLegend>): LayerLegend {
  const bar = legend.colorbars[0]
  const scale: LayerLegend["scale"] = bar
    ? {
        kind: "ramp",
        gradient: bar.gradient,
        low: formatValue(bar.min, bar.unit),
        high: formatValue(bar.max, bar.unit),
      }
    : legend.entries.length > 0
      ? {
          kind: "categories",
          items: legend.entries.map((e) => ({ color: e.color, label: e.name })),
        }
      : null
  return { name: legend.title, unit: legend.busUnit || undefined, scale, hint: null }
}

function build(data: NetworkData, params: NetworkParams, ctx: BuildContext): BuiltLayer {
  const { geo } = data
  const enc = encodingOf(params, data.sources)
  const hiddenCarriers = new Set(params.hiddenCarriers)
  const tables = tablesOf(data, ctx)
  const glyphs = buildGlyphs(geo, tables, enc, hiddenCarriers)
  const colorFor = (c: string) => data.carriers.colorFor(c, ctx.isDark)
  const { buses, branch } = selectionOf(ctx.selection)
  const scene = buildScene({
    geo,
    glyphs,
    encoding: enc,
    selection: buses,
    selectedBranch: branch,
    hidden: new Set(params.hiddenLayers),
    viewBounds: ctx.viewBounds,
    colorFor,
    geometry: params.geometry,
    theme: ctx.isDark ? "dark" : "light",
  })
  const legend = buildLegend({
    glyphs,
    encoding: enc,
    viewBounds: ctx.viewBounds,
    colorFor,
    nameFor: data.carriers.nameFor,
    hiddenCarriers,
  })
  const positions: LngLat[] = geo.locations.x.map((x, i) => [x, geo.locations.y[i]!])
  const bounds: Bounds | null = boundsOf(positions)
  return {
    scene,
    bounds,
    legend: legendOf(legend),
    defaultOpacity: 1,
    detail: { encoding: enc, glyphs, legend, tables } satisfies NetworkLayerDetail,
    hover(pick) {
      const hit = resolvePick(pick, glyphs, geo)
      if (!hit) return null
      return hit.kind === "bus"
        ? { kind: "bus", name: hit.glyph.location, index: hit.glyph.index }
        : { kind: "edge", name: hit.name, index: hit.index }
    },
  }
}

function select(
  data: NetworkData,
  pick: ScenePick,
  current: readonly string[],
  additive: boolean,
): string[] {
  const { geo } = data
  if (pick.kind === "point") {
    if (!geo.locations.name.includes(pick.id)) return [...current]
    const { buses } = selectionOf(current)
    return [...click(buses, pick.id, additive)].map((l) => BUS_PREFIX + l)
  }
  if (pick.kind === "line") {
    const branch = parseBranch(pick.id)
    const { component, name } = geo.edges
    if (!branch || !name.some((n, i) => n === branch.name && component[i] === branch.component))
      return [...current]
    return [BRANCH_PREFIX + branchKeyOf(branch)]
  }
  return [...current]
}

const NO_SOURCES: MapSourcesResponse = { statistics: {}, attributes: {} }
const NO_SNAPSHOTS: MapSnapshotsResponse = {
  datetime: false,
  horizon: null,
  offered: ["all"],
  snapshots: [],
  steps: {},
}

export const networkType: LayerType<NetworkParams, NetworkData, SourceValuesResponse> = {
  id: "network",
  label: "Network",
  source: networkSource,
  params: networkParams,
  accepts: (source) => source.kind === "network",
  load: (source, params, ctx) => {
    const projectId = ctx.projectId
    const path = source.path
    const version = ctx.version ?? null
    const carrier = params.carrier
    return {
      queryKey: ["network-data", projectId, path, version, "map-layer", carrier],
      ...cacheOf(version),
      queryFn: async ({ client }): Promise<LayerLoad<NetworkData>> => {
        // A 404 on geo with no listed version means the network is gone.
        const geoRead = client
          .fetchQuery(mapGeoQuery(projectId, path, version, carrier))
          .catch((error: unknown) => {
            if (isNotFound(error) && version === null) return null
            throw error
          })
        const rest = Promise.allSettled([
          client.fetchQuery(networkMapSourcesQuery(projectId, path, version, carrier)),
          client.fetchQuery(mapSnapshotsQuery(projectId, path, version)),
          client.fetchQuery(networkDetailQuery(projectId, path, version)),
          client.fetchQuery(
            componentDataQuery(projectId, path, version, "Carrier", { limit: 500 }),
          ),
        ])
        const geo = await geoRead
        if (!geo) return { state: "missing", path }
        const [sourcesRead, snapshotsRead, detailRead, tableRead] = await rest
        const sources = sourcesRead.status === "fulfilled" ? sourcesRead.value : NO_SOURCES
        const snapshots = snapshotsRead.status === "fulfilled" ? snapshotsRead.value : NO_SNAPSHOTS
        const detail = detailRead.status === "fulfilled" ? detailRead.value : undefined
        const table = tableRead.status === "fulfilled" ? tableRead.value : undefined
        const map = buildCarrierMap(detail, table)
        // The record version is the network's hash: a re-run or re-upload moves it.
        const data: NetworkData = {
          geo,
          sources,
          snapshots,
          carriers: {
            colorFor: (name, isDark) => carrierColor(name ?? "unknown", map, isDark),
            nameFor: (name) => carrierName(name, map),
          },
          query: { projectId, path, version: geo.version, carrier },
        }
        return { state: "ready", hash: version ?? "", data }
      },
    }
  },
  frames,
  build,
  viewDependent: true,
  pickMode: (interaction) => (interaction === "pan" ? "top" : "none"),
  timeAxis: (data, params) =>
    encodingOf(params, data.sources).timeVarying ? axisOf(data.snapshots) : null,
  Controls: NetworkControls,
  Legend: NetworkLegend,
  Hover: NetworkHover,
  Inspector: NetworkInspector,
  select,
  lasso: (data, hits) => {
    const names = new Set(data.geo.locations.name)
    return hits.filter((h) => h.kind === "point" && names.has(h.id)).map((h) => BUS_PREFIX + h.id)
  },
  search: (data, query) => {
    return searchHits(data.geo, query).map((name) => ({ id: BUS_PREFIX + name, label: name }))
  },
  locate: (data, id) => {
    if (!id.startsWith(BUS_PREFIX)) return null
    const { name, x, y } = data.geo.locations
    const at = name.indexOf(id.slice(BUS_PREFIX.length))
    return at < 0 ? null : [x[at]!, y[at]!]
  },
}
