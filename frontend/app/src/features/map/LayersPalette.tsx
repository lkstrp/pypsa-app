/** The bottom-centre pill of fit, properties opener and basemap. */
import { SlidersHorizontal, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapMenu, PaletteShell } from "@/components/map"

export function LayersPalette({
  onShowSheet,
  onFit,
}: {
  /** Opens the properties sheet; the button shows only while this is given. */
  onShowSheet?(): void
  /** Absent on an empty map, where there is nothing to fit. */
  onFit?(): void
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
