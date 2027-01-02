import type { ComponentType } from "react"
import type { MapSpec } from "@/lib/api/types"
import type { HoverProps, LayerInstance, LayerSource, LayerView } from "./layers/contract"
import type { LayerHover, LayerLegend } from "./layers/presentation"
import type { ResolvedLayer } from "./layers/resolve"
import { layerName } from "./spec"

export interface HoverBlock {
  entryId: string
  title: string
  file: string
  hover: LayerHover
  /** The type's own hover body and the view it reads, when the type has one. */
  custom?: {
    Body: ComponentType<HoverProps<unknown, unknown, unknown>>
    view: LayerView<unknown, unknown, unknown>
  }
}

function stateTextOf(state: ResolvedLayer["state"]): string | null {
  if (state.kind === "state") return state.text
  if (state.kind === "missing") return `${state.path} is missing`
  return state.kind === "ready" ? (state.notice?.text ?? null) : null
}

const PROGRESS_CODES = new Set(["converting", "filling", "live", "remote"])

/** True for a failure, false for a file still on its way. */
function stateIsError(state: ResolvedLayer["state"]): boolean {
  if (state.kind === "missing") return true
  const shown = state.kind === "state" ? state : state.kind === "ready" ? state.notice : undefined
  return !!shown && !PROGRESS_CODES.has(shown.code ?? "")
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
  /** The state text reports a failure rather than progress. */
  stateError: boolean
  /** The opacity drawn: the layer's own, else its type's default. */
  opacity: number
  legend: LayerLegend | null
  instance: LayerInstance
  /** Set when the layer is not drawn at the clock's time: "No data at <clock>, showing <shown>". */
  note?: string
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
export function layerRows(
  spec: MapSpec,
  resolved: ResolvedLayer[],
  notes: Record<string, string> = {},
): LayerRowModel[] {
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
          : state.kind === "ready" && state.hash && saved && state.hash !== saved
            ? "changed"
            : "ok"
      return {
        id: layer.id,
        name: layerName(layer),
        type: layer.type,
        hidden: !layer.visible,
        status,
        stateText: stateTextOf(state),
        stateError: stateIsError(state),
        opacity: r.opacity,
        legend: r.built?.legend ?? null,
        instance: r.instance,
        ...(notes[layer.id] ? { note: notes[layer.id] } : {}),
      }
    })
    .reverse()
}
