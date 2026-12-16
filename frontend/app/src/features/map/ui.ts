/** Sheet, legend card and picker state of a map, keyed by map id so the Layers drawer and the tab share it. */
import { createContext, useEffect } from "react"
import { create } from "zustand"

/** `host` is the editor group whose tab opened the picker, else the first tab host. */
export type MapPicker =
  | null
  | { mode: "add"; host?: string }
  | { mode: "repair"; layerId: string; host?: string }

interface MapUiState {
  sheet: boolean
  /** Whether the Layers drawer is open in the map tab. */
  drawer: boolean
  /** Whether the canvas legend card is expanded. */
  legend: boolean
  picker: MapPicker
}

const IDLE: MapUiState = { sheet: false, drawer: false, legend: true, picker: null }

export const useMapUiStore = create<{
  byMap: Record<string, MapUiState>
  /** Mounted Layers views per map, so exactly one of them or the tab hosts the picker. */
  views: Record<string, number>
  /** Mounted map tabs per map as group ids in mount order. */
  tabHosts: Record<string, string[]>
}>(() => ({ byMap: {}, views: {}, tabHosts: {} }))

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

/** The group of the map tab around the caller. */
export const PickerHostContext = createContext<string | undefined>(undefined)

/** Registers a map tab as a possible picker host while the caller is mounted. */
export function useRegisterTabHost(mapId: string, groupId: string) {
  useEffect(() => {
    useMapUiStore.setState((s) => ({
      tabHosts: { ...s.tabHosts, [mapId]: [...(s.tabHosts[mapId] ?? []), groupId] },
    }))
    return () =>
      useMapUiStore.setState((s) => {
        const hosts = [...(s.tabHosts[mapId] ?? [])]
        const at = hosts.indexOf(groupId)
        if (at >= 0) hosts.splice(at, 1)
        return { tabHosts: { ...s.tabHosts, [mapId]: hosts } }
      })
  }, [mapId, groupId])
}

/** Whether this tab hosts the map's picker. */
export const useIsPickerHost = (mapId: string, groupId: string) =>
  useMapUiStore((s) => {
    const host = s.byMap[mapId]?.picker?.host
    return host ? host === groupId : s.tabHosts[mapId]?.[0] === groupId
  })

export const useHasLayersView = (mapId: string) => useMapUiStore((s) => (s.views[mapId] ?? 0) > 0)

const patch = (mapId: string, next: Partial<MapUiState>) =>
  useMapUiStore.setState((s) => ({
    byMap: { ...s.byMap, [mapId]: { ...(s.byMap[mapId] ?? IDLE), ...next } },
  }))

/** Expands the map's legend card, as a newly selected layer shows it. */
export const expandLegend = (mapId: string) => patch(mapId, { legend: true })

export function useMapUi(mapId: string) {
  const state = useMapUiStore((s) => s.byMap[mapId]) ?? IDLE
  return {
    ...state,
    setSheet: (sheet: boolean) => patch(mapId, { sheet }),
    setDrawer: (drawer: boolean) => patch(mapId, { drawer }),
    setLegend: (legend: boolean) => patch(mapId, { legend }),
    openPicker: (picker: Exclude<MapPicker, null>) => patch(mapId, { picker }),
    closePicker: () => patch(mapId, { picker: null }),
  }
}
