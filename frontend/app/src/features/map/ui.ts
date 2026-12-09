/** Selection, sheet and picker state of a map, keyed by map id so the sidebar view and the tab share it. */
import { useEffect } from "react"
import { create } from "zustand"

export type MapPicker = null | { mode: "add" } | { mode: "repair"; layerId: string }

interface MapUiState {
  selected: string | null
  sheet: boolean
  /** Whether the canvas legend card is expanded. */
  legend: boolean
  picker: MapPicker
}

const IDLE: MapUiState = { selected: null, sheet: false, legend: true, picker: null }

export const useMapUiStore = create<{
  byMap: Record<string, MapUiState>
  /** Mounted Layers views per map, so exactly one of them or the tab hosts the picker. */
  views: Record<string, number>
}>(() => ({ byMap: {}, views: {} }))

const countViews = (mapId: string, by: number) =>
  useMapUiStore.setState((s) => ({
    views: { ...s.views, [mapId]: (s.views[mapId] ?? 0) + by },
  }))

/** Marks a Layers view of this map as mounted, for as long as the caller is. */
export function useRegisterLayersView(mapId: string) {
  useEffect(() => {
    countViews(mapId, 1)
    return () => countViews(mapId, -1)
  }, [mapId])
}

export const useHasLayersView = (mapId: string) => useMapUiStore((s) => (s.views[mapId] ?? 0) > 0)

const patch = (mapId: string, next: Partial<MapUiState>) =>
  useMapUiStore.setState((s) => ({
    byMap: { ...s.byMap, [mapId]: { ...(s.byMap[mapId] ?? IDLE), ...next } },
  }))

export function useMapUi(mapId: string) {
  const state = useMapUiStore((s) => s.byMap[mapId]) ?? IDLE
  return {
    ...state,
    select: (id: string | null) => patch(mapId, { selected: id }),
    setSheet: (sheet: boolean) => patch(mapId, { sheet }),
    setLegend: (legend: boolean) => patch(mapId, { legend }),
    /** A canvas pick: the layer becomes the selected one and its legend card opens; the sheet stays. */
    pick: (id: string) => patch(mapId, { selected: id, legend: true }),
    openPicker: (picker: Exclude<MapPicker, null>) => patch(mapId, { picker }),
    closePicker: () => patch(mapId, { picker: null }),
  }
}
