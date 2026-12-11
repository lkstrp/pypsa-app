/** The bottom-centre pill: fit, pan and lasso, search, the properties opener and the basemap. */
import { SlidersHorizontal, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapMenu, PaletteShell } from "@/components/map"
import { MapTools, type MapSearch } from "./MapTools"
import type { MapMode } from "./selection/use-map-selection"

export function LayersPalette({
  onShowSheet,
  onFit,
  mode,
  onMode,
  lasso = false,
  search = null,
}: {
  /** Opens the properties sheet; the button shows only while this is given. */
  onShowSheet?(): void
  /** Absent on an empty map, where there is nothing to fit. */
  onFit?(): void
  mode?: MapMode
  onMode?(mode: MapMode): void
  /** Whether the active layer's type can lasso; the lasso button is disabled without it. */
  lasso?: boolean
  /** The active type's search, or null when it has none. */
  search?: MapSearch | null
}) {
  return (
    <PaletteShell>
      {onFit && (
        <IconButton
          label="Fit"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          className="max-md:size-11"
          onClick={onFit}
        >
          <Maximize />
        </IconButton>
      )}
      {onMode && <MapTools mode={mode} onMode={onMode} lasso={lasso} search={search} />}
      {onShowSheet && (
        <IconButton
          label="Show properties"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          className="max-md:size-11"
          onClick={onShowSheet}
        >
          <SlidersHorizontal />
        </IconButton>
      )}
      <BasemapMenu />
    </PaletteShell>
  )
}
