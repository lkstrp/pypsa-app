/**
 * Draws one inline definition live, recompiled (never refetched) when the slot's bucketed width or the theme changes.
 */
import { useEffect, useMemo, useRef, useState } from "react"
import { EChart, loadEcharts, type ECharts } from "@/components/chart"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { fileState, isConverting, useChartRender } from "@/lib/api/queries"
import type { DoorErrorBody } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { useIsDark } from "@/lib/theme"
import { ensureBasemap } from "@/components/map"
import { ChartNotes } from "./ChartNotes"
import { compileChart, type Compiled } from "./compilers"
import { drawnUnit } from "./compilers/axes"
import { useKeptHeight } from "./kept-height"
import { useBoxSize, useSlotWidth } from "./slot-size"
import { MIN_HEIGHT } from "./compilers/axes"
import { fileStateText } from "@/lib/chart-style"
import { chartPalette } from "@/lib/chart-style"

/** The slot's height while nothing has been compiled yet. */
export const PENDING_HEIGHT = 360

const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error))

/** Registers the compiled result's basemap before its chart mounts. */
function useBasemap(id: string | null): {
  ready: boolean
  error: string | null
} {
  const [registered, setRegistered] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!id) return
    let cancelled = false
    ensureBasemap(id)
      .then(() => {
        if (!cancelled) setRegistered(id)
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorText(err))
      })
    return () => {
      cancelled = true
    }
  }, [id])
  return { ready: id === null || registered === id, error }
}

/** Registers a compiled option's payload feature maps before its chart mounts, `ready` at once when it names none. */
function useMaps(maps: Compiled["maps"]): {
  ready: boolean
  error: string | null
} {
  const [registered, setRegistered] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Keyed on the names, not the array, since every recompile builds a new array for the same maps.
  const signature = maps ? maps.map((m) => m.key).join("|") : null
  const latest = useRef(maps)
  latest.current = maps
  useEffect(() => {
    const current = latest.current
    if (!current || signature === null) return
    let cancelled = false
    loadEcharts()
      .then((echarts) => {
        for (const { key, geojson } of current) echarts.registerMap(key, geojson)
        if (!cancelled) setRegistered(signature)
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorText(err))
      })
    return () => {
      cancelled = true
    }
  }, [signature])
  return { ready: signature === null || registered === signature, error }
}

/** What a file's door state says in the frame, no taller than the drawing it stands for. */
export function FileState({ state, height }: { state: DoorErrorBody; height: number }) {
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-2 rounded-md border bg-muted/40 p-4 text-center text-sm text-muted-foreground"
      style={{ height: Math.min(height, 240) }}
    >
      <span>{fileStateText(state)}</span>
    </div>
  )
}

export function RenderError({ message, height }: { message: string; height: number }) {
  return (
    <div
      role="alert"
      className="flex items-center justify-center rounded-md border border-destructive/30 bg-destructive/5 p-4 text-center text-sm text-destructive"
      style={{ height: Math.min(height, 240) }}
    >
      {message}
    </div>
  )
}

export function ChartView({
  projectId,
  definition,
  onChart,
  version,
  fill,
}: {
  projectId: string | undefined
  definition: ChartDefinition | null
  /**
   * Both null while the previous definition's chart is held, the instance alone for a payload that fails to draw.
   */
  onChart?: (
    chart: ECharts | null,
    payload: ChartRenderResponse | null,
    axisUnit?: string | null,
  ) => void
  /** Keys the render on the record's version, so the figure redraws when the record is rewritten. */
  version?: string
  /** Draws at the height its parent leaves, instead of the chart's own. */
  fill?: boolean
}) {
  const [boxRef, box] = useBoxSize()
  const boxHeight = fill ? box?.height : undefined
  const {
    data: fetched,
    error,
    isPending,
    isPlaceholderData,
    errorUpdateCount,
  } = useChartRender(projectId, definition, { throwOnError: false }, version)
  // The placeholder after a failure is the previous definition's render, not this one's answer.
  const stale = isPlaceholderData && errorUpdateCount > 0
  // A rewritten network's old render is not shown while the new file converts.
  const data = stale || isConverting(error) ? undefined : fetched
  const isDark = useIsDark()
  const [ref, width] = useSlotWidth()
  const [chart, setChart] = useState<ECharts | null>(null)
  const onChartRef = useRef(onChart)
  onChartRef.current = onChart

  const palette = useMemo(() => (data ? chartPalette(data, isDark) : null), [data, isDark])
  const { compiled, compileError } = useMemo<{
    compiled: Compiled | null
    compileError: string | null
  }>(() => {
    if (!data || !palette || width === undefined) return { compiled: null, compileError: null }
    try {
      return {
        compiled: compileChart(data, {
          width,
          palette,
          ...(boxHeight && { height: Math.max(MIN_HEIGHT, boxHeight) }),
        }),
        compileError: null,
      }
    } catch (err) {
      return { compiled: null, compileError: errorText(err) }
    }
  }, [data, palette, width, boxHeight])
  const { ready: basemapReady, error: basemapError } = useBasemap(compiled?.basemap ?? null)
  const { ready: mapsReady, error: mapsError } = useMaps(compiled?.maps)
  const ready = basemapReady && mapsReady

  // Keeps the last ready compilation drawn while a new one registers, so the chart stays mounted and can tween.
  const [drawn, setDrawn] = useState<{
    projectId: string | undefined
    compiled: Compiled
    data: ChartRenderResponse
  } | null>(null)
  if (
    compiled &&
    data &&
    ready &&
    (drawn?.compiled !== compiled || drawn.projectId !== projectId)
  ) {
    setDrawn({ projectId, compiled, data })
  }
  const state = fileState(error)
  const drawError = compileError ?? basemapError ?? mapsError
  // While a changed definition loads, a draw error is the previous one's and is not shown.
  const failure = error ? (state ? null : error.message) : isPlaceholderData ? null : drawError
  // Without data of its own, or on an error, the drawn chart belongs to another definition.
  const drawnIsCurrent = !stale && !failure && !drawError && !!data
  const shown = drawn?.projectId === projectId && drawnIsCurrent ? drawn : null
  // The previous definition's chart stays up for the tween, but is not this one's to export or name.
  const held = !!shown && (isPlaceholderData || shown.data !== data)
  const payload = held || isPlaceholderData ? null : (data ?? null)

  const axisUnit = shown && !held ? drawnUnit(shown.compiled.option) : undefined

  useEffect(() => {
    onChartRef.current?.(held ? null : chart, payload, axisUnit)
  }, [chart, payload, held, axisUnit])

  const height = (shown?.compiled ?? compiled)?.height ?? PENDING_HEIGHT
  /** Read by `print.ts`, which waits until no chart on the page is drawing. */
  const drawing = !failure && !state && (!shown || held || !chart)
  useKeptHeight(ref, !!(shown || state || failure))
  const loading = !failure && !state && !shown && (isPending || isPlaceholderData || !ready)

  return (
    <div
      ref={ref}
      data-drawing={drawing || undefined}
      className={cn("w-full", fill && "flex h-full min-h-0 flex-col")}
    >
      <div ref={boxRef} className={fill ? "min-h-0 flex-1 overflow-y-auto" : "contents"}>
        {loading && <div className="animate-pulse rounded-md bg-muted" style={{ height }} />}
        {state && <FileState state={state} height={height} />}
        {failure && <RenderError message={failure} height={height} />}
        {shown && (
          <div
            aria-busy={held || undefined}
            className={cn("transition-opacity motion-reduce:transition-none", held && "opacity-50")}
            style={{ height }}
          >
            <EChart
              dataKey={shown.data}
              option={shown.compiled.option}
              afterRender={shown.compiled.afterRender}
              onInit={setChart}
            />
          </div>
        )}
      </div>
      {drawnIsCurrent && <ChartNotes notes={shown?.data.notes} label={palette?.nameFor} />}
    </div>
  )
}
