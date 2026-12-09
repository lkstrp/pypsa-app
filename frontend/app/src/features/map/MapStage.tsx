/** The map stage of the Map tab. */
import { useMemo, useRef, useState, type ReactNode } from "react"
import {
  MapCanvas,
  type MapCanvasHandle,
  type Bounds,
  type SceneGroup,
  type SceneHover,
  type Viewport,
} from "@/components/map"
import { useVersion } from "@/lib/api/queries"
import { LayersHover } from "./LayersHover"
import { LayersPalette } from "./LayersPalette"
import type { ResolvedLayer } from "./layers/resolve"
import { routeHover } from "./layers/resolve"
import type { HoverBlock } from "./model"

const noop = () => {}

/** What the stage needs of a layer to title its hover block. */
export interface StageRow {
  entryId: string
  title: string
  file: string
}

/** Fills its nearest positioned ancestor. */
export function MapStage({
  rows,
  layers,
  groups,
  bounds,
  viewport,
  onViewport,
  onPick,
  onShowSheet,
  legendCard,
  empty,
}: {
  rows: StageRow[]
  /** The resolved layers behind `rows`, for routing hover. */
  layers: ResolvedLayer[]
  groups: SceneGroup[]
  /** The union of the visible layers' bounds, what Fit and the first view cover. */
  bounds: Bounds | null
  viewport: Viewport | null
  onViewport(viewport: Viewport): void
  /** A click on a drawn element, with the layer it belongs to. */
  onPick(layerId: string): void
  /** Opens the properties sheet; the palette shows its button only while this is given. */
  onShowSheet?(): void
  /** The selected layer's legend card, shown bottom-left on the canvas. */
  legendCard?: ReactNode
  /** Shown over the canvas when `rows` is empty; the basemap controls stay. */
  empty?: ReactNode
}) {
  const { data: version } = useVersion({ throwOnError: false })
  const [hover, setHover] = useState<SceneHover | null>(null)
  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const styleUrls = useMemo(
    () => ({
      light: version?.map_style_url || null,
      dark: version?.map_style_url_dark || null,
    }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  const blocks: HoverBlock[] = hover
    ? routeHover(layers, hover.picks).flatMap(({ id, hover: h }) => {
        const row = rows.find((r) => r.entryId === id)
        if (!row) throw new Error(`hover routed to unknown layer ${id}`)
        return [{ entryId: id, title: row.title, file: row.file, hover: h }]
      })
    : []

  return (
    <div ref={frame} className="isolate absolute inset-0 overflow-hidden">
      <MapCanvas
        interleaved
        mode="pan"
        viewport={viewport}
        fitBounds={bounds}
        groups={groups}
        styleUrls={styleUrls}
        onPick={(pick) => {
          if (pick?.layer !== undefined) onPick(pick.layer)
        }}
        onLasso={noop}
        onViewport={onViewport}
        onHover={setHover}
        handleRef={handle}
      >
        {rows.length === 0 && empty}
        <div className="@container pointer-events-none absolute inset-0 z-raised">
          {legendCard && (
            <div className="absolute bottom-16 left-2 z-sticky max-md:bottom-20">{legendCard}</div>
          )}
          {hover && (
            <LayersHover
              blocks={blocks}
              x={hover.x}
              y={hover.y}
              frame={{
                width: frame.current?.clientWidth ?? 0,
                height: frame.current?.clientHeight ?? 0,
              }}
            />
          )}
          <div className="pointer-events-auto">
            <LayersPalette
              onShowSheet={onShowSheet}
              onFit={rows.length > 0 ? () => handle.current?.fit() : undefined}
            />
          </div>
        </div>
      </MapCanvas>
    </div>
  )
}
