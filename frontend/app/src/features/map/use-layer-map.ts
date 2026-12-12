/**
 * The map host's one hook: stage-1 states, the axes of the visible layers, the clock, each
 * layer's time, the frames at those times, the resolved layers and the selection - in that order.
 */
import { useCallback, useMemo, useRef } from "react"
import {
  lassoHits,
  type Bounds,
  type MapCanvasProps,
  type SceneGroup,
  type ScenePick,
} from "@/components/map"
import type { Axis } from "./clock/axis"
import { bucketLabel } from "./clock/axis"
import type { ClockValue } from "./clock/clock"
import { useClock, type UseClock } from "./clock/use-clock"
import type {
  LayerInstance,
  LayerRegistry,
  LayerState,
  LayerType,
  LayerView,
  LoadContext,
} from "./layers/contract"
import { resolveLayers, routeHover, sameItems, type ResolvedLayer } from "./layers/resolve"
import { stabilize, useFrameStage, useLoadStage } from "./layers/use-layer-states"
import type { HoverBlock } from "./model"
import type { MapSelection, SelectionLayer } from "./selection/selection"
import { useMapSelection, type MapSelectionApi } from "./selection/use-map-selection"

const NO_KEYS: readonly string[] = []

export interface UseLayerMapArgs {
  registry: LayerRegistry
  /** Bottom-first. Hosts memoise this. */
  instances: LayerInstance[]
  ctx: LoadContext
  /** Record versions by source path, for types that load by version. */
  versions?: Readonly<Record<string, string | null>>
  /** The committed clock (the tab's `t` field) and its writer. */
  clock: { value: ClockValue; onValue(v: ClockValue): void }
  /** The map's one selection (tab scratch) and its writer. */
  selection: { value: MapSelection; onValue(v: MapSelection): void }
  isDark: boolean
  /** Layer titles by instance id, for hover blocks and the active view. */
  titles: Record<string, string>
  /** States the host already holds, by instance id; those instances are not loaded. */
  preloaded?: Record<string, LayerState<unknown>>
  /** The visible bounds, for view-dependent types. */
  viewBounds?: Bounds | null
  /** A layer's own controls write its params here; the host owns the instances. */
  onParams?(id: string, next: unknown): void
}

export interface LayerMap {
  layers: ResolvedLayer[]
  groups: SceneGroup[]
  /** The union of the visible layers' bounds. */
  bounds: Bounds | null
  /** The merged axis of the visible time-varying layers; null when there are none. */
  merged: Axis | null
  clock: UseClock
  /** Mode, search, picks and Escape over the one selection; `selection.selection.active` is the layer that owns it. */
  selection: MapSelectionApi
  /** Replaces the active layer's selected keys. */
  setKeys(keys: string[]): void
  /** The handlers a `MapCanvas` takes for mode, click and lasso. */
  canvas: Pick<MapCanvasProps, "mode" | "onPick" | "onLasso">
  /** One block per layer under the cursor, topmost first. */
  hoverBlocks(picks: ScenePick[]): HoverBlock[]
  /** The active layer as its own components see it; null while none can be active. */
  activeView: LayerView<unknown, unknown, unknown> | null
  activeType: LayerType<unknown, unknown, unknown> | null
  /** "No data at <clock>, showing <shown>" by instance id, for layers not drawn at the clock's time. */
  notes: Record<string, string>
  /** Every instance's state, by id. */
  states: Record<string, LayerState<unknown>>
}

export function useLayerMap(args: UseLayerMapArgs): LayerMap {
  const { registry, instances, ctx, isDark, titles, preloaded, viewBounds = null } = args

  // Stage 1, for every instance the host does not already hold.
  const toLoad = instances.filter((i) => !preloaded?.[i.id])
  const fetched = useLoadStage(registry, toLoad, ctx, args.versions)
  let at = 0
  const loaded = instances.map((i) => preloaded?.[i.id] ?? fetched[at++]!)

  // The axes of the visible layers; one entry per layer keeps its identity while payload and params hold.
  const axisOf = useRef(new Map<string, { data: unknown; params: unknown; axis: Axis | null }>())
  const prevAxes = useRef<Record<string, Axis>>({})
  const nextAxes: Record<string, Axis> = {}
  for (const id of axisOf.current.keys()) {
    if (!instances.some((i) => i.id === id)) axisOf.current.delete(id)
  }
  instances.forEach((instance, i) => {
    const state = loaded[i]!
    if (!instance.visible || state.kind !== "ready") return
    const hit = axisOf.current.get(instance.id)
    const axis =
      hit && hit.data === state.data && hit.params === instance.params
        ? hit.axis
        : (registry.get(instance.type).timeAxis?.(state.data, instance.params) ?? null)
    axisOf.current.set(instance.id, {
      data: state.data,
      params: instance.params,
      axis,
    })
    if (axis) nextAxes[instance.id] = axis
  })
  const sameAxes =
    Object.keys(nextAxes).length === Object.keys(prevAxes.current).length &&
    Object.keys(nextAxes).every((id) => nextAxes[id] === prevAxes.current[id])
  if (!sameAxes) prevAxes.current = nextAxes

  const clock = useClock({
    axes: prevAxes.current,
    value: args.clock.value,
    onValue: args.clock.onValue,
  })

  // Stage 2 over the visible layers; a hidden layer keeps its stage-1 state and fetches no frames.
  const visible = instances.filter((i) => i.visible)
  const framed = useFrameStage(
    registry,
    visible,
    visible.map((i) => loaded[instances.indexOf(i)]!),
    clock.times,
  )
  const prevStates = useRef<Record<string, LayerState<unknown>>>({})
  const merged: Record<string, LayerState<unknown>> = {}
  instances.forEach((instance, i) => {
    merged[instance.id] = instance.visible ? framed[instance.id]! : loaded[i]!
  })
  prevStates.current = stabilize(prevStates.current, merged)
  const states = prevStates.current

  // Layers a pick can land on, and the one that owns the selection. A pick on a layer without
  // `select` still makes it active, with no keys.
  const selectionLayers = useMemo(
    () =>
      instances.flatMap((instance): SelectionLayer[] => {
        const state = states[instance.id]
        if (!instance.visible || state?.kind !== "ready") return []
        return [{ id: instance.id, type: registry.get(instance.type), data: state.data }]
      }),
    [instances, states, registry],
  )
  const { value: stored, onValue } = args.selection
  // The layers panel can make a hidden or unloaded layer active, else the topmost selecting layer is.
  const selectable = selectionLayers.filter((l) => l.type.select || l.type.lasso || l.type.search)
  const activeId = instances.some((i) => i.id === stored.active)
    ? stored.active
    : (selectable[selectable.length - 1]?.id ?? null)
  const effective = useMemo<MapSelection>(
    () => (activeId === stored.active ? stored : { active: activeId, keys: [] }),
    [activeId, stored],
  )
  const writeSelection = useCallback(
    (next: MapSelection) => {
      if (next.active === effective.active && sameItems(next.keys, effective.keys)) return
      onValue(next)
    },
    [effective, onValue],
  )
  const selection = useMapSelection(selectionLayers, effective, writeSelection)
  const { mode } = selection

  const selections = useMemo(
    () => (activeId ? { [activeId]: effective.keys } : {}),
    [activeId, effective.keys],
  )
  const resolved = useMemo(
    () =>
      resolveLayers(registry, instances, states, {
        isDark,
        times: clock.times,
        selection: NO_KEYS,
        selections,
        viewBounds,
        interaction: mode,
      }),
    [registry, instances, states, isDark, clock.times, selections, viewBounds, mode],
  )
  const { layers, groups, bounds } = resolved

  const onParamsRef = useRef(args.onParams)
  onParamsRef.current = args.onParams
  const viewOf = useCallback(
    (layer: ResolvedLayer): LayerView<unknown, unknown, unknown> | null => {
      if (layer.state.kind !== "ready" || !layer.built) return null
      const id = layer.instance.id
      return {
        instance: layer.instance,
        title: titles[id] ?? "",
        data: layer.state.data,
        frames: layer.frames,
        params: layer.instance.params,
        built: layer.built,
        time: layer.time,
        selection: id === activeId ? effective.keys : NO_KEYS,
        onParams: (next) => onParamsRef.current?.(id, next),
      }
    },
    [titles, activeId, effective.keys],
  )

  const activeLayer = layers.find((l) => l.instance.id === activeId && l.instance.visible)
  const activeView = useMemo(
    () => (activeLayer ? viewOf(activeLayer) : null),
    [activeLayer, viewOf],
  )
  const activeType = activeLayer ? registry.get(activeLayer.instance.type) : null

  const notes = useMemo(() => {
    const out: Record<string, string> = {}
    if (!clock.merged || clock.live.at === null) return out
    const asked = bucketLabel(clock.live.step, clock.live.at, clock.merged.datetime)
    for (const layer of layers) {
      if (layer.time && !layer.time.exact)
        out[layer.instance.id] = `No data at ${asked}, showing ${layer.time.label}`
    }
    return out
  }, [layers, clock.merged, clock.live])

  const hoverBlocks = useCallback(
    (picks: ScenePick[]): HoverBlock[] =>
      routeHover(layers, picks).flatMap(({ id, hover }) => {
        const layer = layers.find((l) => l.instance.id === id)!
        const Body = registry.get(layer.instance.type).Hover
        const view = Body ? viewOf(layer) : null
        return [
          {
            entryId: id,
            title: titles[id] ?? "",
            file: layer.instance.source.path,
            hover,
            ...(Body && view ? { custom: { Body, view } } : {}),
          },
        ]
      }),
    [layers, registry, titles, viewOf],
  )

  const setKeys = useCallback(
    (keys: string[]) => {
      if (activeId) writeSelection({ active: activeId, keys })
    },
    [activeId, writeSelection],
  )

  const { onPick: pickWith, onLasso: lassoWith } = selection
  const canvas = useMemo<LayerMap["canvas"]>(
    () => ({
      mode,
      onPick: (pick, mods) => pickWith(pick ? [pick] : [], mods),
      onLasso: (polygon, mods) => {
        const points = layers.find((l) => l.instance.id === activeId)?.built?.scene.points
        if (!points || !activeId) return
        const ids = lassoHits(
          points.map((p) => ({ id: p.id, position: p.position })),
          polygon,
        )
        lassoWith(
          ids.map((id): ScenePick => ({ kind: "point", id, layer: activeId })),
          mods,
        )
      },
    }),
    [mode, pickWith, lassoWith, layers, activeId],
  )

  return {
    layers,
    groups,
    bounds,
    merged: clock.merged,
    clock,
    selection,
    setKeys,
    canvas,
    hoverBlocks,
    activeView,
    activeType,
    notes,
    states,
  }
}
