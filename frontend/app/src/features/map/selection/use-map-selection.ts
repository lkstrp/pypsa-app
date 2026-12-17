/** The map host's selection hook: mode, picks, lasso, search and Escape over a controlled MapSelection. */
import { useCallback, useMemo, useState } from "react"
import type { ScenePick } from "@/components/map"
import type { SearchHit } from "../layers/contract"
import {
  applyLasso,
  applyPick,
  clearSelection,
  setActive as setActiveOf,
  type MapSelection,
  type SelectionLayer,
} from "./selection"

export type MapMode = "pan" | "lasso"

export interface MapSelectionApi {
  selection: MapSelection
  /** Picks arrive topmost first; ignored outside pan mode. */
  onPick(picks: ScenePick[], mods: { shift: boolean }): void
  onLasso(hits: ScenePick[], mods: { shift: boolean }): void
  search: {
    query: string
    onQuery(q: string): void
    hits: SearchHit[]
    onPick(id: string): void
  }
  clear(): void
  setActive(id: string | null): void
  mode: MapMode
  setMode(mode: MapMode): void
  onSurfaceKeyDown(e: React.KeyboardEvent<HTMLDivElement>): void
}

const NO_HITS: SearchHit[] = []

export function useMapSelection(
  layers: readonly SelectionLayer[],
  value: MapSelection,
  onValue: (next: MapSelection) => void,
): MapSelectionApi {
  const [asked, setMode] = useState<MapMode>("pan")
  // A lasso asked for outlives the layer that allowed it only as a stored choice, never as the mode in effect.
  const canLasso = !!layers.find((l) => l.id === value.active)?.type.lasso
  const mode: MapMode = asked === "lasso" && canLasso ? "lasso" : "pan"
  const [query, onQuery] = useState("")

  const onPick = useCallback(
    (picks: ScenePick[], mods: { shift: boolean }) => {
      if (mode !== "pan") return
      onValue(applyPick(value, picks, layers, mods.shift))
    },
    [mode, value, layers, onValue],
  )

  const onLasso = useCallback(
    (hits: ScenePick[], mods: { shift: boolean }) =>
      onValue(applyLasso(value, hits, layers, mods.shift)),
    [value, layers, onValue],
  )

  const clear = useCallback(() => onValue(clearSelection(value)), [value, onValue])
  const setActive = useCallback(
    (id: string | null) => onValue(setActiveOf(value, id)),
    [value, onValue],
  )

  const hits = useMemo(() => {
    const layer = layers.find((l) => l.id === value.active)
    return layer?.type.search && query ? layer.type.search(layer.data, query) : NO_HITS
  }, [layers, value.active, query])

  const onSearchPick = useCallback(
    (id: string) => {
      if (value.active !== null) onValue({ active: value.active, keys: [id] })
    },
    [value.active, onValue],
  )

  // Surface-scoped rather than a window listener, so an Escape aimed elsewhere does not clear the selection.
  // An Escape that clears something is claimed, so the Layers drawer stays open for the next one.
  const onSurfaceKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key !== "Escape" || value.keys.length === 0) return
      e.preventDefault()
      onValue(clearSelection(value))
    },
    [value, onValue],
  )

  return {
    selection: value,
    onPick,
    onLasso,
    search: { query, onQuery, hits, onPick: onSearchPick },
    clear,
    setActive,
    mode,
    setMode,
    onSurfaceKeyDown,
  }
}
