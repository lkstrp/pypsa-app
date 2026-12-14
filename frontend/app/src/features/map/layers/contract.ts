/** What a layer type provides to the map. */
import type { ComponentType } from "react"
import type { UseQueryOptions } from "@tanstack/react-query"
import type { z } from "zod"
import type { Bounds, LngLat, PickMode, Scene, ScenePick } from "@/components/map"
import type { Axis, TimeRequest } from "@/features/map/clock/axis"
import type { LayerHover, LayerLegend } from "./presentation"
import type { LayerSource } from "./source"

export type { LayerSource }

/** A `queryOptions(...)` result with an open key type. */
// oxlint-disable-next-line typescript/no-explicit-any
export type QueryOptions<D> = UseQueryOptions<D, Error, D, any>

/**
 * A second-stage query. `binding` names what the slot shows (channel, source and time step, not the window): the
 * host carries a slot's previous frame to the next window only while the binding is unchanged.
 */
export type FrameQuery<D> = QueryOptions<D> & { binding?: string }

export interface LayerInstance<P = unknown> {
  id: string
  type: string
  source: LayerSource
  params: P
  visible: boolean
  opacity?: number
  name?: string
}

/** What a layer load answers: the data with its source hash, or the path of a source that is gone. */
export type LayerLoad<D> =
  | { state: "ready"; hash: string; data: D }
  | { state: "missing"; path: string }

export type LayerState<D> =
  | {
      kind: "ready"
      hash: string
      data: D
      notice?: { text: string; code?: string }
      frames?: readonly unknown[]
    }
  | { kind: "missing"; path: string }
  | { kind: "state"; text: string; code?: string }
  | { kind: "pending" }

export interface LoadContext {
  projectId: string
  /** The version of the record behind a layer's source path, filled per layer by the host. */
  version: string | undefined
}

/** The time a layer is drawn at: what to fetch, which frame is shown and how to name it. */
export interface LayerTime {
  request: TimeRequest
  shown: number
  exact: boolean
  label: string
}

export interface FrameContext {
  time: LayerTime | null
}

export interface BuildContext {
  isDark: boolean
  time: LayerTime | null
  selection: readonly string[]
  viewBounds: Bounds | null
  frames: readonly unknown[]
}

/** A search match: the id it selects and the text to list. */
export interface SearchHit {
  id: string
  label: string
}

export interface BuiltLayer {
  scene: Scene
  bounds: Bounds | null
  legend: LayerLegend | null
  defaultOpacity: number
  hover(pick: ScenePick): LayerHover | null
  /** What the type derived while building, for its own Legend, Hover and Inspector; opaque to the host. */
  detail?: unknown
}

/** Everything a layer's own components see of it. */
export interface LayerView<P, D, F = never> {
  instance: LayerInstance<P>
  title: string
  data: D
  frames: readonly (F | undefined)[]
  params: P
  built: BuiltLayer
  time: LayerTime | null
  selection: readonly string[]
  onParams(next: P): void
}

/** A layer's hover card body: the view plus the hover its `built.hover` returned. */
export type HoverProps<P, D, F = never> = LayerView<P, D, F> & {
  hover: LayerHover
}

/** A layer's inspector: the view plus the ways it changes the map's selection or jumps to the tables. */
export type InspectorProps<P, D, F = never> = LayerView<P, D, F> & {
  onSelection(keys: string[]): void
  onShowInTables(component: string, row: string): void
}

export interface LayerType<P, D, F = never> {
  id: string
  label: string
  source: z.ZodType<LayerSource>
  /** Strict; `params.parse({})` yields the defaults. */
  params: z.ZodType<P>
  load(source: LayerSource, params: P, ctx: LoadContext): QueryOptions<LayerLoad<D>>
  /** Whether a freshly picked source can be drawn by this type. */
  accepts(source: LayerSource): boolean
  /**
   * Params for a freshly picked source the defaults may not draw. `draws` renders the source
   * with candidate params and says whether that succeeded.
   */
  initialParams?(draws: (params: P) => Promise<boolean>): Promise<P>
  /** Second-stage queries that depend on time, run once `load` is ready. Slot k is the same thing from one call to the next, so `build` reads `frames[k]`. */
  frames?(data: D, params: P, ctx: FrameContext): FrameQuery<F>[]
  build(data: D, params: P, ctx: BuildContext): BuiltLayer
  /** Whether `build` reads `ctx.viewBounds`; others are not rebuilt on a camera move. */
  viewDependent?: boolean
  /** Default: pan picks the stack, lasso picks nothing. */
  pickMode?(interaction: "pan" | "lasso"): PickMode
  timeAxis?(data: D, params: P): Axis | null
  /**
   * Hand-written params editor; `data` is the last loaded payload, for options the schema leaves
   * open, and null while the layer has not rendered (pending, or failed on these params).
   */
  Controls?: ComponentType<{
    params: P
    data: D | null
    onParams(next: P): void
    /** Set for a viewer: the controls show the params but write nothing. */
    disabled?: boolean
  }>
  Legend?: ComponentType<LayerView<P, D, F>>
  Hover?: ComponentType<HoverProps<P, D, F>>
  Inspector?: ComponentType<InspectorProps<P, D, F>>
  select?(data: D, pick: ScenePick, current: readonly string[], additive: boolean): string[]
  lasso?(data: D, hits: ScenePick[]): string[]
  search?(data: D, query: string): SearchHit[]
  /** Where a search hit's id sits on the map, or null when the id has no position. */
  locate?(data: D, id: string): LngLat | null
}

export interface LayerRegistry {
  get(type: string): LayerType<unknown, unknown, unknown>
  defaults(type: string): unknown
  /** Accepting types, in registration order. */
  typesFor(source: LayerSource): string[]
  inferType(source: LayerSource): string | null
  parse(raw: unknown): LayerInstance
  instanceSchema: z.ZodType<LayerInstance>
  jsonSchema(): object
}
