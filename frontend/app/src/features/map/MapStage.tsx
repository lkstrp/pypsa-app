/** The map stage of the Map tab. */
import { useMemo, useRef, useState, type ReactNode, type Ref } from "react"
import {
  MapCanvas,
  type Bounds,
  type MapCanvasHandle,
  type SceneHover,
  type Viewport,
} from "@/components/map"
import { useVersion } from "@/lib/api/queries"
import { LayersHover } from "./LayersHover"
import { LayersPalette } from "./LayersPalette"
import { SEARCH_MIN_ZOOM } from "./selection/selection"
import { clockOf, selectionOf } from "./clock/clock"
import { TimeStrip } from "./clock/TimeStrip"
import type { LayerMap } from "./use-layer-map"

const noop = () => {}

/** Fills its nearest positioned ancestor. */
export function MapStage({
  map,
  empty,
  viewport,
  onViewport,
  onShowInTables = noop,
  onShowSheet,
  drawer,
  onToggleDrawer,
  legendCard,
  emptyState,
  stripRef,
}: {
  /** What `useLayerMap` made of the host's layers: groups, bounds, clock, selection and hover. */
  map: LayerMap
  /** Whether the map has no layers: nothing to fit, and `emptyState` shows over the canvas. */
  empty: boolean
  viewport: Viewport | null
  onViewport(viewport: Viewport, bounds: Bounds | null): void
  /** The active layer's inspector asks to open a table row. */
  onShowInTables?(layerId: string, component: string, row: string): void
  /** Opens the properties sheet; the palette shows its button only while this is given. */
  onShowSheet?(): void
  /** Whether the Layers drawer is open, and its toggle on the palette. */
  drawer?: boolean
  onToggleDrawer?(): void
  /** The active layer's legend card, for a type without its own `Legend`. */
  legendCard?: ReactNode
  /** Shown over the canvas when the map is empty; the basemap controls stay. */
  emptyState?: ReactNode
  /** The time strip's box, mounted only while a layer varies in time. */
  stripRef?: Ref<HTMLDivElement>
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
  const blocks = hover ? map.hoverBlocks(hover.picks) : []
  const { activeView: view, activeType, merged, clock, selection } = map
  const Legend = activeType?.Legend
  const Inspector = activeType?.Inspector

  const onSearchPick = (id: string) => {
    selection.search.onPick(id)
    const at = activeType?.locate?.(view?.data, id)
    if (at) handle.current?.flyTo(at, Math.max(viewport?.zoom ?? 0, SEARCH_MIN_ZOOM))
  }

  return (
    <div className="isolate absolute inset-0 flex flex-col overflow-hidden">
      <div
        ref={frame}
        tabIndex={-1}
        className="relative min-h-0 flex-1 overflow-hidden focus-visible:-outline-offset-2"
        onPointerDown={(e) => {
          // A prevented press, such as a slider thumb that already has focus, stays put.
          if (e.defaultPrevented) return
          // A portaled popover bubbles here through React but sits outside the frame in the DOM.
          if (!(e.target instanceof Element) || !e.currentTarget.contains(e.target)) return
          if (e.target.closest("[data-map-chrome]")) return
          e.currentTarget.focus({ preventScroll: true })
        }}
        onKeyDown={selection.onSurfaceKeyDown}
      >
        <MapCanvas
          interleaved
          mode={map.canvas.mode}
          viewport={viewport}
          fitBounds={map.bounds}
          groups={map.groups}
          styleUrls={styleUrls}
          onPick={map.canvas.onPick}
          onLasso={map.canvas.onLasso}
          onViewport={onViewport}
          onHover={setHover}
          handleRef={handle}
        >
          {empty && emptyState}
          <div className="@container pointer-events-none absolute inset-0 z-raised">
            <div
              data-map-chrome
              className="absolute inset-y-2 right-2 z-sticky flex flex-col items-end gap-2"
            >
              {view && Inspector && (
                <Inspector
                  {...view}
                  onSelection={map.setKeys}
                  onShowInTables={(component, row) =>
                    onShowInTables(view.instance.id, component, row)
                  }
                />
              )}
            </div>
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
            {view && Legend ? (
              <div data-map-chrome className="pointer-events-auto">
                <Legend {...view} />
              </div>
            ) : (
              legendCard && (
                <div
                  data-map-chrome
                  className="absolute bottom-16 left-2 z-sticky max-md:bottom-20"
                >
                  {legendCard}
                </div>
              )
            )}
            <div data-map-chrome className="pointer-events-auto">
              <LayersPalette
                drawer={drawer}
                onToggleDrawer={onToggleDrawer}
                onShowSheet={onShowSheet}
                onFit={empty ? undefined : () => handle.current?.fit()}
                mode={selection.mode}
                onMode={selection.setMode}
                lasso={!!activeType?.lasso}
                search={activeType?.search ? { ...selection.search, onPick: onSearchPick } : null}
              />
            </div>
          </div>
        </MapCanvas>
      </div>
      {merged && (
        <div ref={stripRef} className="shrink-0">
          <TimeStrip
            axis={merged}
            value={selectionOf(clock.live, merged)}
            onChange={(sel) => clock.setLive(clockOf(sel, merged))}
            onCommit={(sel) => clock.commit(clockOf(sel, merged))}
            playing={clock.playing}
            onPlayingChange={clock.setPlaying}
          />
        </div>
      )}
    </div>
  )
}
