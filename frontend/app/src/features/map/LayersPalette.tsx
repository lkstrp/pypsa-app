/** The bottom-centre pill: fit, pan and lasso, search, the properties opener and the basemap. */
import { Layers, SlidersHorizontal, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapMenu, PaletteShell } from "@/components/map"
import { MapTools, type MapSearch } from "./MapTools"
import type { MapMode } from "./selection/use-map-selection"

export function LayersPalette({
  drawer = false,
  onToggleDrawer,
  onShowSheet,
  onFit,
  mode,
  onMode,
  lasso = false,
  search = null,
}: {
  /** Whether the Layers drawer is open. */
  drawer?: boolean
  /** Toggles the Layers drawer; the button shows only while this is given. */
  onToggleDrawer?(): void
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
      {onToggleDrawer && (
        <IconButton
          label="Layers"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          aria-pressed={drawer}
          className="max-md:size-11"
          onClick={onToggleDrawer}
        >
          <Layers />
        </IconButton>
      )}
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
