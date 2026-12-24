import { useRef } from "react"
import { useQueries } from "@tanstack/react-query"
import { fileStateText } from "@/lib/chart-style"
import { fileState } from "@/lib/api/queries"
import { POLL_INTERVAL, READY_REFETCH_INTERVAL } from "./chart-query"
import type {
  LayerInstance,
  LayerLoad,
  LayerRegistry,
  LayerState,
  LayerTime,
  LoadContext,
  FrameQuery,
} from "./contract"

function stateOf(error: Error): Extract<LayerState<unknown>, { kind: "state" }> {
  const state = fileState(error)
  return {
    kind: "state",
    text: state ? fileStateText(state) : error.message,
    ...(state ? { code: state.state } : {}),
  }
}

function sameState(a: LayerState<unknown>, b: LayerState<unknown>): boolean {
  if (a.kind !== b.kind) return false
  if (a.kind === "ready" && b.kind === "ready") {
    return (
      a.data === b.data &&
      a.hash === b.hash &&
      a.notice?.text === b.notice?.text &&
      a.notice?.code === b.notice?.code &&
      a.loading === b.loading &&
      a.frames?.length === b.frames?.length &&
      (a.frames ?? []).every((f, k) => f === b.frames?.[k])
    )
  }
  if (a.kind === "state" && b.kind === "state") return a.text === b.text && a.code === b.code
  if (a.kind === "missing" && b.kind === "missing") return a.path === b.path
  return true
}

type Loaded = readonly LayerState<unknown>[]

function combineLoaded(
  results: { data?: LayerLoad<unknown>; error: Error | null }[],
): LayerState<unknown>[] {
  return results.map((r): LayerState<unknown> => {
    if (r.data?.state === "missing") return { kind: "missing", path: r.data.path }
    if (r.data !== undefined) {
      // A failed refetch over retained data keeps the data and surfaces the file state as a notice.
      const state = r.error ? fileState(r.error) : null
      return {
        kind: "ready",
        hash: r.data.hash,
        data: r.data.data,
        ...(state ? { notice: { text: fileStateText(state), code: state.state } } : {}),
      }
    }
    if (r.error) return stateOf(r.error)
    return { kind: "pending" }
  })
}

/** `next` with every entry that did not change replaced by the previous one; the previous record itself when nothing changed. */
export function stabilize(
  prev: Record<string, LayerState<unknown>>,
  next: Record<string, LayerState<unknown>>,
): Record<string, LayerState<unknown>> {
  const out: Record<string, LayerState<unknown>> = {}
  for (const [id, entry] of Object.entries(next)) {
    const old = prev[id]
    out[id] = old && sameState(old, entry) ? old : entry
  }
  const same =
    Object.keys(out).length === Object.keys(prev).length &&
    Object.keys(out).every((id) => out[id] === prev[id])
  return same ? prev : out
}

function versionedCtx(
  ctx: LoadContext,
  versions: Readonly<Record<string, string | null>> | undefined,
  instance: LayerInstance,
): LoadContext {
  const path = instance.source.path
  if (!versions || !(path in versions)) return ctx
  return { ...ctx, version: versions[path] ?? undefined }
}

/**
 * Stage 1: each instance's payload (or its failure), by position in `instances`. `versions` holds
 * the record version of a source path; an instance whose path is in it loads with that version.
 */
export function useLoadStage(
  registry: LayerRegistry,
  instances: LayerInstance[],
  ctx: LoadContext,
  versions?: Readonly<Record<string, string | null>>,
): Loaded {
  return useQueries({
    queries: instances.map((instance) => ({
      ...registry
        .get(instance.type)
        .load(instance.source, instance.params, versionedCtx(ctx, versions, instance)),
      throwOnError: false,
      refetchInterval: (q: { state: { error: unknown; data: unknown } }) => {
        const state = fileState(q.state.error)?.state
        if (state === "live") return POLL_INTERVAL
        return q.state.data ? READY_REFETCH_INTERVAL : false
      },
    })),
    combine: combineLoaded,
  })
}

/**
 * Stage 2: runs each ready layer's `frames` queries at that layer's time, holding the previous
 * frame while the next loads. `loaded` is the stage-1 result, aligned with `instances`.
 */
export function useFrameStage(
  registry: LayerRegistry,
  instances: LayerInstance[],
  loaded: Loaded,
  times: Record<string, LayerTime | null>,
): Record<string, LayerState<unknown>> {
  const planned: { index: number; queries: FrameQuery<unknown>[] }[] = []
  instances.forEach((instance, index) => {
    const state = loaded[index]!
    const frames = registry.get(instance.type).frames
    if (state.kind !== "ready" || !frames) return
    const queries = frames(state.data, instance.params, { time: times[instance.id] ?? null })
    if (queries.length) planned.push({ index, queries })
  })

  // No placeholder data: a new window is a new query, so the previous frame is carried below,
  // where it can be checked against the slot's binding.
  const frames = useQueries({
    queries: planned.flatMap((p) =>
      p.queries.map(({ binding: _binding, ...q }) => ({ ...q, throwOnError: false })),
    ),
    combine: (results) => {
      const byIndex = new Map<number, { data: unknown; error: Error | null; waiting: boolean }[]>()
      let at = 0
      for (const p of planned) {
        byIndex.set(
          p.index,
          p.queries.map(() => {
            const r = results[at++]
            // A `skipToken` slot is idle, not waiting.
            return {
              data: r?.data,
              error: r?.error ?? null,
              waiting: r?.isPending === true && r.fetchStatus !== "idle",
            }
          }),
        )
      }
      return byIndex
    },
  })

  // Per instance and slot, the previous frame is carried for as long as the payload and the
  // slot's binding stay the same.
  type Kept = {
    data: unknown
    frames: readonly unknown[]
    bindings: readonly (string | undefined)[]
  }
  const last = useRef(new Map<string, Kept>())
  const prevOut = useRef<Record<string, LayerState<unknown>>>({})
  const kept = new Map<string, Kept>()
  const next: Record<string, LayerState<unknown>> = {}
  instances.forEach((instance, i) => {
    const state = loaded[i]!
    const own = frames.get(i)
    let entry: LayerState<unknown> = state
    if (state.kind === "ready" && own) {
      const failed = own.find((f) => f.data === undefined && f.error)
      const loading = own.some((f) => f.waiting)
      const bindings = planned.find((p) => p.index === i)!.queries.map((q) => q.binding)
      const prev = last.current.get(instance.id)
      const same = prev && prev.data === state.data
      const before = same ? prev.frames : []
      let merged: readonly unknown[] = own.map(
        (f, k) => f.data ?? (same && prev.bindings[k] === bindings[k] ? before[k] : undefined),
      )
      if (before.length === merged.length && merged.every((f, k) => f === before[k])) {
        merged = before
      }
      kept.set(instance.id, { data: state.data, frames: merged, bindings })
      if (failed?.error) {
        // A failed slot is an undefined frame, its last good frame stays in `kept`.
        const failure = stateOf(failed.error)
        entry = {
          ...state,
          frames: merged.map((f, k) =>
            own[k]!.data === undefined && own[k]!.error ? undefined : f,
          ),
          notice: { text: failure.text, ...(failure.code ? { code: failure.code } : {}) },
          ...(loading ? { loading: true as const } : {}),
        }
      } else {
        entry = { ...state, frames: merged, ...(loading ? { loading: true as const } : {}) }
      }
    }
    next[instance.id] = entry
  })
  last.current = kept
  prevOut.current = stabilize(prevOut.current, next)
  return prevOut.current
}
