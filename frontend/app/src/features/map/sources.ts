/** The add-layer picker's entries: the project's sources grouped, each with the type it is added as. */
import type { MapSources } from "@/lib/api/types"
import type { LayerSource } from "./layers/contract"
import { LAYER_TYPES } from "./layers/registry"

export interface PickerEntry {
  source: LayerSource
  name: string
  type: string
}

export interface PickerGroup {
  label: string
  entries: PickerEntry[]
}

export function pickerGroups(
  sources: MapSources,
  filter: (source: LayerSource) => boolean = () => true,
): PickerGroup[] {
  const entries = (items: { name: string; path: string }[], kind: LayerSource["kind"]) =>
    items.flatMap((item): PickerEntry[] => {
      const source: LayerSource = { kind, path: item.path }
      const type = LAYER_TYPES.inferType(source)
      return type && filter(source) ? [{ source, name: item.name, type }] : []
    })
  return [
    { label: "Networks", entries: entries(sources.networks, "network") },
    { label: "Run files", entries: entries(sources.run_files, "file") },
    { label: "Project files", entries: entries(sources.project_files, "file") },
  ]
}
