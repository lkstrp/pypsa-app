import type { MapSpec } from "@/lib/api/types"
import type { BuiltLayer, LayerInstance, LayerSource } from "./layers/contract"
import type { LayerHover, LayerLegend } from "./layers/presentation"
import type { ResolvedLayer } from "./layers/resolve"
import { layerName } from "./spec"

export interface LayerRow {
  entryId: string
  title: string
  file: string
  origin: string
  hidden: boolean
  opacity: number
  legend: LayerLegend | null
  stateText: string | null
  layer: BuiltLayer | null
  /** The instance behind the row, for the type's controls. */
  instance: LayerInstance
}

export interface HoverBlock {
  entryId: string
  title: string
  file: string
  hover: LayerHover
}

/** One row of the layers list, top-first. */
export interface LayerRowModel {
  id: string
  name: string
  type: string
  hidden: boolean
  /** `changed`: the source's hash differs from the one saved with the layer. */
  status: "ok" | "changed" | "missing"
  stateText: string | null
  /** The opacity drawn: the layer's own, else its type's default. */
  opacity: number
  legend: LayerLegend | null
  instance: LayerInstance
}

/** The spec's layers as instances, bottom-first. */
export function specInstances(spec: MapSpec): LayerInstance[] {
  return (spec.layers ?? []).map((layer) => ({
    id: layer.id,
    type: layer.type,
    // The saved hash is left out, so marking a change seen does not refetch the layer.
    source: { kind: layer.source.kind, path: layer.source.path } as LayerSource,
    params: layer.params,
    visible: layer.visible,
    opacity: layer.opacity ?? undefined,
    name: layer.name ?? undefined,
  }))
}

/** The spec's layers as list rows, top-first (the reverse of draw order). */
export function layerRows(spec: MapSpec, resolved: ResolvedLayer[]): LayerRowModel[] {
  const byId = new Map(resolved.map((r) => [r.instance.id, r]))
  return (spec.layers ?? [])
    .map((layer): LayerRowModel => {
      const r = byId.get(layer.id)
      if (!r) throw new Error(`layer ${layer.id} has no resolved layer`)
      const { state } = r
      const saved = layer.source.hash
      const status =
        state.kind === "missing"
          ? "missing"
          : state.kind === "ready" && saved && state.hash !== saved
            ? "changed"
            : "ok"
      return {
        id: layer.id,
        name: layerName(layer),
        type: layer.type,
        hidden: !layer.visible,
        status,
        stateText:
          state.kind === "state"
            ? state.text
            : state.kind === "missing"
              ? `${state.path} is missing`
              : null,
        opacity: r.opacity,
        legend: r.built?.legend ?? null,
        instance: r.instance,
      }
    })
    .reverse()
}
