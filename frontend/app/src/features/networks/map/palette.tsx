/**
 * The map's floating tool palette, mode switch, search, layer visibility
 * and basemap, fit-to-network. One bottom-centre pill so the chrome never
 * competes with the drawing for space.
 */
import { Layers, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapItems, PaletteShell, useBasemap } from "@/components/map"
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { MapTools, type BranchLayer, type MapMode } from "@/features/map"

export function MapPalette(props: {
  mode: MapMode
  onMode: (m: MapMode) => void
  onFit: () => void
  search: {
    query: string
    onQuery: (q: string) => void
    hits: string[]
    onPick: (loc: string) => void
  }
  layers: {
    keys: BranchLayer[]
    hidden: ReadonlySet<string>
    onToggle: (k: string) => void
    hasGeometry: boolean
    geometry: boolean
    onGeometry: (v: boolean) => void
  }
}) {
  const { mode, onMode, onFit, search, layers } = props
  const basemap = useBasemap()

  return (
    <PaletteShell>
      <MapTools
        mode={mode}
        onMode={onMode}
        search={{
          query: search.query,
          onQuery: search.onQuery,
          hits: search.hits.map((loc) => ({ id: loc, label: loc })),
          onPick: search.onPick,
        }}
      />

      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <IconButton
              label="Layers"
              variant="ghost"
              size="icon-sm"
              shape="pill"
              className="max-md:size-11"
            />
          }
        >
          <Layers />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="center" side="top">
          {layers.keys.map((k) => (
            <DropdownMenuCheckboxItem
              key={k.key}
              checked={!layers.hidden.has(k.key)}
              onCheckedChange={() => layers.onToggle(k.key)}
              closeOnClick={false}
            >
              <span className="min-w-0 truncate">
                {k.component}
                {k.carrier ? ` · ${k.carrier}` : ""}
              </span>
            </DropdownMenuCheckboxItem>
          ))}
          {layers.hasGeometry && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuCheckboxItem
                checked={layers.geometry}
                onCheckedChange={() => layers.onGeometry(!layers.geometry)}
                closeOnClick={false}
              >
                Real line paths
              </DropdownMenuCheckboxItem>
            </>
          )}
          <DropdownMenuSeparator />
          <BasemapItems value={basemap.basemap} onChange={basemap.set} />
        </DropdownMenuContent>
      </DropdownMenu>

      <IconButton
        label="Fit to network"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={onFit}
      >
        <Maximize />
      </IconButton>
    </PaletteShell>
  )
}
