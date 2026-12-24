/** Turns layer instances and their load states into engine groups, bounds and routed hover. */
import {
  unionBounds,
  type Bounds,
  type Scene,
  type SceneGroup,
  type ScenePick,
} from "@/components/map"
import type { Axis } from "../clock/axis"
import type {
  BuildContext,
  BuiltLayer,
  LayerInstance,
  LayerRegistry,
  LayerState,
  LayerTime,
} from "./contract"
import { withOpacity } from "./opacity"
import type { LayerHover } from "./presentation"

export interface ResolvedLayer {
  instance: LayerInstance
  built: BuiltLayer | null
  state: LayerState<unknown>
  opacity: number
  timeAxis: Axis | null
  frames: readonly unknown[]
  time: LayerTime | null
}

const NO_FRAMES: readonly unknown[] = []
const PENDING: LayerState<unknown> = { kind: "pending" }

interface Cached {
  type: unknown
  params: unknown
  isDark: boolean
  time: LayerTime | null
  frames: readonly unknown[]
  selection: readonly string[]
  viewBounds: Bounds | null
  built: BuiltLayer
  alpha: number
  scene: Scene
}

export function sameItems(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a === b || (a.length === b.length && a.every((x, i) => x === b[i]))
}

/** Cached per payload and instance id, so an opacity change only re-applies alpha. */
const cache = new WeakMap<object, Map<string, Cached>>()

function buildCached(
  type: ReturnType<LayerRegistry["get"]>,
  instance: LayerInstance,
  data: unknown,
  buildCtx: BuildContext,
  opacityOf: (built: BuiltLayer) => number,
): { built: BuiltLayer; opacity: number; scene: Scene } {
  const hit =
    typeof data === "object" && data !== null ? (cache.get(data)?.get(instance.id) ?? null) : null
  if (
    hit &&
    hit.type === type &&
    hit.params === instance.params &&
    hit.isDark === buildCtx.isDark &&
    hit.time === buildCtx.time &&
    hit.selection === buildCtx.selection &&
    sameItems(hit.frames, buildCtx.frames) &&
    (!type.viewDependent || hit.viewBounds === buildCtx.viewBounds)
  ) {
    const opacity = opacityOf(hit.built)
    if (opacity !== hit.alpha) {
      hit.alpha = opacity
      hit.scene = withOpacity(hit.built.scene, opacity)
    }
    return { built: hit.built, opacity, scene: hit.scene }
  }
  const built = type.build(data, instance.params, buildCtx)
  const opacity = opacityOf(built)
  const scene = withOpacity(built.scene, opacity)
  if (typeof data === "object" && data !== null) {
    const perData = cache.get(data) ?? new Map<string, Cached>()
    perData.set(instance.id, {
      type,
      params: instance.params,
      isDark: buildCtx.isDark,
      time: buildCtx.time,
      frames: buildCtx.frames,
      selection: buildCtx.selection,
      viewBounds: buildCtx.viewBounds,
      built,
      alpha: opacity,
      scene,
    })
    cache.set(data, perData)
  }
  return { built, opacity, scene }
}

interface ContentRecord {
  type: unknown
  data: unknown
  params: string
  frames: readonly unknown[]
  shown: number | undefined
  token: object
}

/** A host's last content token per instance id. */
export type ContentRecords = Map<string, ContentRecord>

/**
 * The instance's token, new when its type, payload, params, frames or shown time differ from the last build.
 */
function contentToken(
  records: ContentRecords,
  type: unknown,
  instance: LayerInstance,
  state: Extract<LayerState<unknown>, { kind: "ready" }>,
  frames: readonly unknown[],
  shown: number | undefined,
): object | undefined {
  if (state.loading) return undefined
  const params = JSON.stringify(instance.params)
  const last = records.get(instance.id)
  if (
    last &&
    last.type === type &&
    last.data === state.data &&
    last.params === params &&
    last.shown === shown &&
    sameItems(last.frames, frames)
  )
    return last.token
  const token = {}
  records.set(instance.id, { type, data: state.data, params, frames, shown, token })
  return token
}

/** `instances` are bottom-first; the groups come out in the same order. */
export function resolveLayers(
  registry: LayerRegistry,
  instances: LayerInstance[],
  states: Record<string, LayerState<unknown>>,
  ctx: Omit<BuildContext, "time" | "frames"> & {
    /** Each layer's time by instance id. */
    times?: Record<string, LayerTime | null>
    /** Selection keys by instance id; a layer not listed gets `selection`. */
    selections?: Record<string, readonly string[]>
    interaction: "pan" | "lasso"
    contents?: ContentRecords
  },
): { layers: ResolvedLayer[]; groups: SceneGroup[]; bounds: Bounds | null } {
  const { interaction, times = {}, selections = {}, contents = new Map(), ...shared } = ctx
  const ids = new Set(instances.map((i) => i.id))
  for (const id of contents.keys()) if (!ids.has(id)) contents.delete(id)
  const groups: SceneGroup[] = []
  const visibleBounds: Bounds[] = []

  const layers = instances.map((instance): ResolvedLayer => {
    const type = registry.get(instance.type)
    const state = states[instance.id] ?? PENDING
    if (state.kind !== "ready") {
      return {
        instance,
        built: null,
        state,
        opacity: instance.opacity ?? 1,
        timeAxis: null,
        frames: NO_FRAMES,
        time: times[instance.id] ?? null,
      }
    }
    const time = times[instance.id] ?? null
    const frames = state.frames ?? NO_FRAMES
    const buildCtx: BuildContext = {
      ...shared,
      selection: selections[instance.id] ?? shared.selection,
      time,
      frames,
    }
    const timeAxis = type.timeAxis?.(state.data, instance.params) ?? null
    const { built, opacity, scene } = buildCached(
      type,
      instance,
      state.data,
      buildCtx,
      (b) => instance.opacity ?? b.defaultOpacity,
    )
    const content = contentToken(contents, type, instance, state, frames, time?.shown)
    if (instance.visible) {
      groups.push({
        id: instance.id,
        scene,
        content,
        pick: type.pickMode?.(interaction) ?? (interaction === "pan" ? "stack" : "none"),
      })
      if (built.bounds) visibleBounds.push(built.bounds)
    }
    return { instance, built, state, opacity, timeAxis, frames, time }
  })

  return { layers, groups, bounds: unionBounds(visibleBounds) }
}

/** One hover per layer with a hit, in pick order (topmost first). */
export function routeHover(
  layers: ResolvedLayer[],
  picks: ScenePick[],
): { id: string; hover: LayerHover }[] {
  const byId = new Map(layers.map((layer) => [layer.instance.id, layer]))
  const seen = new Set<string>()
  const out: { id: string; hover: LayerHover }[] = []
  for (const pick of picks) {
    const { layer: id, ...bare } = pick
    if (id === undefined) throw new Error("A pick without a layer cannot be routed")
    if (seen.has(id)) continue
    const hover = byId.get(id)?.built?.hover(bare as ScenePick)
    if (!hover) continue
    seen.add(id)
    out.push({ id, hover })
  }
  return out
}
