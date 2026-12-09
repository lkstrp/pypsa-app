/** The map stage shared by the Map tab and the Open on map dialog. */
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { MapCanvas, type MapCanvasHandle, type SceneHover, type Viewport } from "@/components/map"
import { useVersion } from "@/lib/api/queries"
import { LayersHover } from "./LayersHover"
import { LayersPalette } from "./LayersPalette"
import { SEARCH_MIN_ZOOM } from "./selection/selection"
import { clockOf, selectionOf } from "./clock/clock"
import { TimeStrip } from "./clock/TimeStrip"
import type { LayerMap } from "./use-layer-map"
import type { LayerRow } from "./model"

/** Tailwind `@3xl` container breakpoint, below which the panel collapses to an overlay. */
const NARROW_PX = 768

const noop = () => {}

/** True while the element is narrower than the `@3xl` breakpoint. */
function useNarrow(ref: { current: HTMLElement | null }) {
  const [narrow, setNarrow] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setNarrow(el.clientWidth > 0 && el.clientWidth < NARROW_PX)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [ref])
  return narrow
}

/** Fills its nearest positioned ancestor. */
export function MapStage({
  map,
  rows,
  viewport,
  onViewport,
  onShowInTables = noop,
  panel,
  onPanel,
  renderPanel,
  empty,
}: {
  /** What `useLayerMap` made of the host's layers: groups, bounds, clock, selection and hover. */
  map: LayerMap
  rows: LayerRow[]
  viewport: Viewport | null
  onViewport(viewport: Viewport): void
  /** The active layer's inspector asks to open a table row. */
  onShowInTables?(layerId: string, component: string, row: string): void
  /** Whether the panel is open on a wide frame, a narrow frame keeps its own sheet state. */
  panel: boolean
  onPanel(open: boolean): void
  /** The panel to show, given the callback that closes it. */
  renderPanel(close: () => void): ReactNode
  /** Shown instead of the overlay when `rows` is empty. */
  empty?: ReactNode
}) {
  const { data: version } = useVersion({ throwOnError: false })
  const [hover, setHover] = useState<SceneHover | null>(null)
  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const narrow = useNarrow(frame)
  const [sheet, setSheet] = useState(false)
  const shown = narrow ? sheet : panel
  const setShown = narrow ? setSheet : onPanel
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
          {rows.length === 0 ? (
            empty
          ) : (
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
                {shown && renderPanel(() => setShown(false))}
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
              {view && Legend && (
                <div data-map-chrome className="pointer-events-auto">
                  <Legend {...view} />
                </div>
              )}
              <div data-map-chrome className="pointer-events-auto">
                <LayersPalette
                  panel={shown}
                  onShow={() => setShown(true)}
                  onFit={() => handle.current?.fit()}
                  mode={selection.mode}
                  onMode={selection.setMode}
                  lasso={!!activeType?.lasso}
                  search={activeType?.search ? { ...selection.search, onPick: onSearchPick } : null}
                />
              </div>
            </div>
          )}
        </MapCanvas>
      </div>
      {merged && (
        <TimeStrip
          axis={merged}
          value={selectionOf(clock.live, merged)}
          onChange={(sel) => clock.setLive(clockOf(sel, merged))}
          onCommit={(sel) => clock.commit(clockOf(sel, merged))}
          playing={clock.playing}
          onPlayingChange={clock.setPlaying}
        />
      )}
    </div>
  )
}
