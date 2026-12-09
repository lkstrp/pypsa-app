/** What a layer type provides to the map. */
import type { ComponentType } from "react"
import type { UseQueryOptions } from "@tanstack/react-query"
import type { z } from "zod"
import type { Bounds, PickMode, Scene, ScenePick } from "@/components/map"
import type { LayerHover, LayerLegend } from "./presentation"
import type { LayerSource } from "./source"

export type { LayerSource }

/** A `queryOptions(...)` result with an open key type. */
// oxlint-disable-next-line typescript/no-explicit-any
export type QueryOptions<D> = UseQueryOptions<D, Error, D, any>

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
  | { kind: "ready"; hash: string; data: D }
  | { kind: "missing"; path: string }
  | { kind: "state"; text: string; code?: string }
  | { kind: "pending" }

export interface LoadContext {
  projectId: string
}

export interface BuildContext {
  isDark: boolean
  time: string | null
  selection: ReadonlySet<string>
}

export interface BuiltLayer {
  scene: Scene
  bounds: Bounds | null
  legend: LayerLegend | null
  defaultOpacity: number
  hover(pick: ScenePick): LayerHover | null
}

export interface LayerType<P, D> {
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
  build(data: D, params: P, ctx: BuildContext): BuiltLayer
  /** Default: pan picks the stack, lasso picks nothing. */
  pickMode?(interaction: "pan" | "lasso"): PickMode
  /** ISO timestamps. */
  timeAxis?(data: D, params: P): readonly string[] | null
  /**
   * Hand-written params editor; `data` is the last loaded payload, for options the schema leaves
   * open, and null while the layer has not rendered (pending, or failed on these params).
   */
  Controls?: ComponentType<{ params: P; data: D | null; onParams(next: P): void }>
  Inspector?: ComponentType<{ data: D; params: P; selection: ReadonlySet<string> }>
}

export interface LayerRegistry {
  get(type: string): LayerType<unknown, unknown>
  defaults(type: string): unknown
  /** Accepting types, in registration order. */
  typesFor(source: LayerSource): string[]
  inferType(source: LayerSource): string | null
  parse(raw: unknown): LayerInstance
  instanceSchema: z.ZodType<LayerInstance>
  jsonSchema(): object
}
