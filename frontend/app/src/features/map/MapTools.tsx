/** The pan/lasso mode buttons and the bus search popover, shared by the map palettes. */
import { useId } from "react"
import { Hand, Lasso, Search } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Surface } from "@/components/ui/surface"
import type { SearchHit } from "./layers/contract"
import type { MapMode } from "./selection/use-map-selection"

const HIT_CAP = 8

export interface MapSearch {
  query: string
  onQuery(query: string): void
  hits: SearchHit[]
  onPick(id: string): void
}

export function MapTools({
  mode,
  onMode,
  lasso = true,
  search,
}: {
  mode: MapMode | undefined
  onMode(mode: MapMode): void
  /** Whether lasso is available; the button is disabled without it. */
  lasso?: boolean
  /** The search, or null to disable the search button. */
  search: MapSearch | null
}) {
  const searchId = useId()
  const hits = search?.hits.slice(0, HIT_CAP) ?? []
  return (
    <>
      <IconButton
        label="Pan"
        aria-pressed={mode === "pan"}
        variant={mode === "pan" ? "secondary" : "ghost"}
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={() => onMode("pan")}
      >
        <Hand />
      </IconButton>
      <IconButton
        label="Lasso select"
        aria-pressed={mode === "lasso"}
        variant={mode === "lasso" ? "secondary" : "ghost"}
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        disabled={!lasso}
        onClick={() => onMode("lasso")}
      >
        <Lasso />
      </IconButton>
      <Popover>
        <PopoverTrigger
          render={
            <IconButton
              label="Search buses"
              variant="ghost"
              size="icon-sm"
              shape="pill"
              className="max-md:size-11"
              disabled={!search}
            />
          }
        >
          <Search />
        </PopoverTrigger>
        {search && (
          <PopoverContent align="center" side="top">
            <FieldLabel htmlFor={searchId} className="sr-only">
              Search buses
            </FieldLabel>
            <Input
              id={searchId}
              placeholder="Search buses…"
              value={search.query}
              onChange={(e) => search.onQuery(e.target.value)}
              autoFocus
            />
            {hits.length > 0 && (
              <div className="flex flex-col">
                {hits.map((hit) => (
                  <Surface
                    key={hit.id}
                    variant="hit"
                    render={<button type="button" />}
                    className="px-1.5 py-1 text-left text-sm"
                    onClick={() => search.onPick(hit.id)}
                  >
                    {hit.label}
                  </Surface>
                ))}
              </div>
            )}
          </PopoverContent>
        )}
      </Popover>
    </>
  )
}
