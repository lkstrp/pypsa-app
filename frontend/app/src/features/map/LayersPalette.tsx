/** The bottom-centre pill: fit, pan and lasso, search, the panel opener (only while the panel is closed) and the basemap. */
import { ListTree, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapMenu, PaletteShell } from "@/components/map"
import { MapTools, type MapSearch } from "./MapTools"
import type { MapMode } from "./selection/use-map-selection"

export function LayersPalette({
  panel,
  onShow,
  onFit,
  mode,
  onMode,
  lasso = false,
  search = null,
}: {
  panel: boolean
  onShow(): void
  onFit(): void
  mode?: MapMode
  onMode?(mode: MapMode): void
  /** Whether the active layer's type can lasso; the lasso button is disabled without it. */
  lasso?: boolean
  /** The active type's search, or null when it has none. */
  search?: MapSearch | null
}) {
  return (
    <PaletteShell>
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
      {onMode && <MapTools mode={mode} onMode={onMode} lasso={lasso} search={search} />}
      {!panel && (
        <IconButton
          label="Show layers"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          className="max-md:size-11"
          onClick={onShow}
        >
          <ListTree />
        </IconButton>
      )}
      <BasemapMenu />
    </PaletteShell>
  )
}
