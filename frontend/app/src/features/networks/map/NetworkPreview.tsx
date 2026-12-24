/**
 * The network tab's Map section: one network layer on the map engine, with the toolbar, palette
 * pill, legend, inspector and time strip around the canvas. The layer's params live in the tab's
 * URL fields, its clock in `t`, its picked keys in the map scratch slot.
 */
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react"
import { HoverShell, MapCanvas, type MapCanvasHandle, type SceneHover } from "@/components/map"
import { Button } from "@/components/ui/button"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Spinner } from "@/components/ui/spinner"
import {
  useMapGeo,
  useNetworkMapSources,
  useProjectNetworks,
  useRecordVersion,
  useVersion,
} from "@/lib/api/queries"
import { useIsDark } from "@/lib/theme"
import { cn } from "@/lib/utils"
import { PaneSkeleton, useScratch, useSetFields, useTabField } from "@/workspace"
import {
  branchKeys,
  BUS_PREFIX,
  clockOf,
  formatClock,
  LAYER_TYPES,
  NetworkToolbar,
  parseClock,
  SEARCH_MIN_ZOOM,
  seedNetworkMap,
  selectionOf,
  TimeStrip,
  useLayerMap,
  useOpenAsMap,
  type ClockValue,
  type NetworkParams,
} from "@/features/map"
import type { Bounds } from "@/components/map"
import { MAP_FIELDS } from "./fields"
import { MapPalette } from "./palette"
import { fieldsFromParams, paramsFromFields, type PreviewFields } from "./preview-fields"

const LAYER_ID = "network"
const TITLES = { [LAYER_ID]: "" }

const FIELD_NAMES = Object.keys(
  fieldsFromParams(paramsFromFields({} as PreviewFields)),
) as (keyof PreviewFields)[]

const sameValue = (a: unknown, b: unknown) =>
  Array.isArray(a) && Array.isArray(b)
    ? a.length === b.length && a.every((v, i) => v === b[i])
    : a === b

export default function NetworkPreview({
  projectId,
  path,
  trailing,
}: {
  projectId: string
  path: string
  /** The host's own toolbar controls, after the selection badge. */
  trailing?: ReactNode
}) {
  const [carrier] = useTabField("carrier")
  const [size] = useTabField("size")
  const [buscolor] = useTabField("buscolor")
  const [width] = useTabField("width")
  const [branchcolor] = useTabField("branchcolor")
  const [buscmap] = useTabField("buscmap")
  const [branchcmap] = useTabField("branchcmap")
  const [flow] = useTabField("flow")
  const [pie] = useTabField("pie")
  const [split] = useTabField("split")
  const [scale] = useTabField("scale")
  const [hidden] = useTabField("hidden")
  const [hiddencarriers] = useTabField("hiddencarriers")
  const [geometry] = useTabField("geometry")
  const [t, setT] = useTabField("t")
  const [viewport, setViewport] = useTabField("v")
  const setFields = useSetFields()
  const [stored, setStored] = useScratch("map")

  const params = useMemo(
    () =>
      paramsFromFields({
        carrier,
        size,
        buscolor,
        width,
        branchcolor,
        buscmap,
        branchcmap,
        flow,
        pie,
        split,
        scale,
        hidden,
        hiddencarriers,
        geometry,
      }),
    [
      carrier,
      size,
      buscolor,
      width,
      branchcolor,
      buscmap,
      branchcmap,
      flow,
      pie,
      split,
      scale,
      hidden,
      hiddencarriers,
      geometry,
    ],
  )

  /** Writes only the fields whose value changed. */
  const onParams = useCallback(
    (next: NetworkParams) => {
      const was = fieldsFromParams(params)
      const now = fieldsFromParams(next)
      const patch: Record<string, string> = {}
      for (const name of FIELD_NAMES) {
        if (sameValue(was[name], now[name])) continue
        const { codec } = MAP_FIELDS.find((f) => f.name === name)!
        patch[name] = (codec as { format(v: unknown): string }).format(now[name])
      }
      if (Object.keys(patch).length > 0) setFields(patch)
    },
    [params, setFields],
  )

  const { version } = useRecordVersion(projectId, path, { throwOnError: false })
  const { data: listing } = useProjectNetworks(projectId, { throwOnError: false })
  // A failed background refetch must not tear the layer down.
  const listed = listing !== undefined
  const instances = useMemo(
    () =>
      listed
        ? [
            {
              id: LAYER_ID,
              type: "network",
              source: { kind: "network" as const, path },
              params,
              visible: true,
            },
          ]
        : [],
    [listed, path, params],
  )
  const clockValue = useMemo(() => parseClock(t), [t])
  const openAsMap = useOpenAsMap()
  const name = listing?.data.find((n) => n.path === path)?.name ?? path
  const onClock = useCallback((v: ClockValue) => setT(formatClock(v)), [setT])
  const selectionValue = useMemo(
    () => ({ active: stored.active || null, keys: stored.keys }),
    [stored.active, stored.keys],
  )
  const onSelection = useCallback(
    (next: { active: string | null; keys: string[] }) =>
      setStored({ active: next.active ?? "", keys: next.keys }),
    [setStored],
  )
  const isDark = useIsDark()
  const [viewBounds, setViewBounds] = useState<Bounds | null>(null)

  const map = useLayerMap({
    registry: LAYER_TYPES,
    instances,
    ctx: { projectId, version: version ?? undefined },
    clock: { value: clockValue, onValue: onClock },
    selection: { value: selectionValue, onValue: onSelection },
    isDark,
    titles: TITLES,
    viewBounds,
    onParams: (_id, next) => onParams(next as NetworkParams),
  })

  // The toolbar and palette read the catalog as it arrives, not only once the whole layer is ready.
  const { data: geo } = useMapGeo(projectId, path, carrier, { throwOnError: false })
  const { data: sources } = useNetworkMapSources(projectId, path, carrier, { throwOnError: false })
  const { data: styles } = useVersion({ throwOnError: false })
  const styleUrls = useMemo(
    () => ({
      light: styles?.map_style_url || null,
      dark: styles?.map_style_url_dark || null,
    }),
    [styles?.map_style_url, styles?.map_style_url_dark],
  )

  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const [hover, setHover] = useState<SceneHover | null>(null)

  const { selection, activeView: view, activeType, merged, clock } = map
  const state = map.states[LAYER_ID]
  const Legend = activeType?.Legend
  const Inspector = activeType?.Inspector
  const blocks = hover ? map.hoverBlocks(hover.picks) : []

  const layerKeys = useMemo(() => (geo ? branchKeys(geo) : []), [geo])
  const hasGeometry = !!geo && geo.edges.geometry.some((g) => g !== null)
  const noCoords = !!geo && geo.carriers.length > 0 && geo.locations.name.length === 0
  const loading = !state || state.kind === "pending"
  const notice =
    state?.kind === "state"
      ? { text: state.text, destructive: !state.code }
      : state?.kind === "ready" && state.notice
        ? { text: state.notice.text, destructive: true }
        : geo && geo.dropped > 0
          ? {
              text: `${geo.dropped} buses without coordinates are not on the map`,
              destructive: false,
            }
          : null

  const onSearchPick = (location: string) => {
    selection.search.onPick(BUS_PREFIX + location)
    const at = activeType?.locate?.(view?.data, BUS_PREFIX + location)
    if (at) handle.current?.flyTo(at, Math.max(viewport?.zoom ?? 0, SEARCH_MIN_ZOOM))
  }

  return (
    <div className="isolate flex h-full w-full flex-col overflow-hidden">
      <NetworkToolbar
        params={params}
        onParams={onParams}
        data={geo ? { geo, sources } : undefined}
        selectionCount={selection.selection.keys.length}
        onClearSelection={selection.clear}
        trailing={
          <>
            {openAsMap && (
              <Button
                variant="outline"
                size="xs"
                shape="pill"
                className="h-7 px-2.5"
                onClick={() => openAsMap(seedNetworkMap({ path, name, params, clock: clockValue }))}
              >
                Open as map
              </Button>
            )}
            {trailing}
          </>
        }
      />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={frame}
          tabIndex={-1}
          className="absolute inset-0 focus-visible:-outline-offset-2"
          onPointerDown={(e) => e.currentTarget.focus({ preventScroll: true })}
          onKeyDown={selection.onSurfaceKeyDown}
        >
          <MapCanvas
            groups={map.groups}
            viewport={viewport}
            fitBounds={map.bounds}
            styleUrls={styleUrls}
            mode={map.canvas.mode}
            onPick={map.canvas.onPick}
            onHover={setHover}
            onLasso={map.canvas.onLasso}
            onViewport={(next, bounds) => {
              setViewport(next)
              setViewBounds(bounds)
            }}
            handleRef={handle}
          />
        </div>

        {noCoords && (
          <div className="absolute inset-0 z-raised flex items-center justify-center bg-background text-sm text-muted-foreground">
            No buses with usable coordinates
          </div>
        )}

        {loading && !geo && map.groups.length === 0 && (
          <div className="absolute inset-0 z-raised bg-background">
            <PaneSkeleton />
          </div>
        )}
        {loading && (geo || map.groups.length > 0) && (
          <div className="absolute inset-0 flex items-center justify-center bg-background/40">
            <Spinner delay={0} />
          </div>
        )}

        <div className="@container pointer-events-none absolute inset-0 z-raised">
          {/* The inset caps the inspector card's height so a long selection scrolls inside it. */}
          <div className="absolute inset-y-2 right-2 flex flex-col items-end gap-2">
            {notice && (
              <div className="pointer-events-auto max-w-xs shrink-0">
                <Alert
                  variant={notice.destructive ? "destructive" : "default"}
                  className="bg-popover shadow-sm ring-1 ring-foreground/10"
                >
                  <AlertDescription>{notice.text}</AlertDescription>
                </Alert>
              </div>
            )}

            {view && Inspector && (
              <Inspector
                {...view}
                onSelection={map.setKeys}
                onShowInTables={(component, row) =>
                  setFields({ section: "tables", component, row })
                }
              />
            )}
          </div>

          {geo && (
            <div className="pointer-events-auto">
              <MapPalette
                mode={map.canvas.mode ?? "pan"}
                onMode={selection.setMode}
                onFit={() => handle.current?.fit()}
                search={{
                  query: selection.search.query,
                  onQuery: selection.search.onQuery,
                  hits: selection.search.hits.map((h) => h.label),
                  onPick: onSearchPick,
                }}
                layers={{
                  keys: layerKeys,
                  hidden: new Set(params.hiddenLayers),
                  onToggle: (key) =>
                    onParams({
                      ...params,
                      hiddenLayers: params.hiddenLayers.includes(key)
                        ? params.hiddenLayers.filter((k) => k !== key)
                        : [...params.hiddenLayers, key],
                    }),
                  hasGeometry,
                  geometry: params.geometry,
                  onGeometry: (on) => onParams({ ...params, geometry: on }),
                }}
              />
            </div>
          )}

          {view && Legend && (
            // The 288px inspector and the 192px legend do not fit side by side on a narrow canvas.
            <div
              className={cn(
                "pointer-events-auto",
                selection.selection.keys.length > 0 && "@max-lg:hidden",
              )}
            >
              <Legend {...view} />
            </div>
          )}

          {hover && blocks.length > 0 && (
            <HoverShell
              x={hover.x}
              y={hover.y}
              frame={{
                width: frame.current?.clientWidth ?? 0,
                height: frame.current?.clientHeight ?? 0,
              }}
              className="flex w-56 flex-col gap-1.5 p-3"
            >
              {blocks.map(
                (b) =>
                  b.custom && <b.custom.Body key={b.entryId} {...b.custom.view} hover={b.hover} />,
              )}
            </HoverShell>
          )}
        </div>
      </div>

      {merged && (
        <TimeStrip
          key={path}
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
