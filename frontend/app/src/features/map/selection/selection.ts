/** The map's one selection: scratch keys owned by a single active layer, with picks routed to that layer's type. */
import type { ScenePick } from "@/components/map"
import type { LayerType } from "../layers/contract"

export interface MapSelection {
  active: string | null
  keys: string[]
}

/** What the reducer needs of a layer: its id, the type's selection hooks, and its loaded data. */
export interface SelectionLayer {
  id: string
  type: Pick<LayerType<unknown, unknown, unknown>, "select" | "lasso" | "search">
  data: unknown
}

const bare = ({ layer: _layer, ...rest }: ScenePick): ScenePick => rest as ScenePick

/** Only the topmost pick counts; its layer becomes active and a switch drops the old keys. */
export function applyPick(
  sel: MapSelection,
  picks: ScenePick[],
  layers: readonly SelectionLayer[],
  additive: boolean,
): MapSelection {
  const top = picks[0]
  if (!top) return clearSelection(sel)
  const layer = layers.find((l) => l.id === top.layer)
  if (!layer) return sel
  const current = sel.active === layer.id ? sel.keys : []
  const keys = layer.type.select?.(layer.data, bare(top), current, additive) ?? []
  return { active: layer.id, keys }
}

/** Replaces the active layer's keys with its type's reading of the hits that landed on it. */
export function applyLasso(
  sel: MapSelection,
  hits: ScenePick[],
  layers: readonly SelectionLayer[],
): MapSelection {
  const layer = layers.find((l) => l.id === sel.active)
  if (!layer?.type.lasso) return sel
  const own = hits.filter((h) => h.layer === layer.id).map(bare)
  return { active: layer.id, keys: layer.type.lasso(layer.data, own) }
}

export function clearSelection(sel: MapSelection): MapSelection {
  return { active: sel.active, keys: [] }
}

export function setActive(sel: MapSelection, id: string | null): MapSelection {
  return sel.active === id ? sel : { active: id, keys: [] }
}
