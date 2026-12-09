/**
 * The tab clock: one time value per map tab, `step` plus the instant `at`,
 * which every time-varying layer resolves to its own snapshot or bucket.
 * Pure module, no side effects.
 */

import type { LayerTime } from "../layers/contract"
import {
  bucketLabel,
  bucketStarts,
  requestFor,
  type Axis,
  type Step,
  type TimeSelection,
} from "./axis"

/** `at` is epoch ms on a datetime clock and an index position otherwise, null on `all`. */
export interface ClockValue {
  step: Step
  at: number | null
}

const ALL_CLOCK: ClockValue = { step: "all", at: null }

const STEPS: readonly Step[] = ["all", "M", "W", "D", "snapshot"]

const NUMBER = /^-?\d+(\.\d+)?$/

/** The `t` field as a clock, `all` for an empty, unparsable or old-format (`<step>/<iso>`) value. */
export function parseClock(raw: string): ClockValue {
  const colon = raw.indexOf(":")
  const step = (colon < 0 ? raw : raw.slice(0, colon)) as Step
  if (!STEPS.includes(step)) return { ...ALL_CLOCK }
  if (step === "all") return { ...ALL_CLOCK }
  if (colon < 0) return { ...ALL_CLOCK }
  const rest = raw.slice(colon + 1).trim()
  if (!rest) return { ...ALL_CLOCK }
  const at = NUMBER.test(rest) ? Number(rest) : Date.parse(rest)
  return Number.isNaN(at) ? { ...ALL_CLOCK } : { step, at }
}

/** The `t` field for a clock, `<step>:<ISO>` on a datetime clock, `<step>:<index>` otherwise, `all` for the whole horizon. */
export function formatClock(v: ClockValue): string {
  if (v.step === "all" || v.at === null) return "all"
  // An epoch-ms value is far above any index position.
  return `${v.step}:${Math.abs(v.at) >= EPOCH_FLOOR ? new Date(v.at).toISOString() : v.at}`
}

/** Below this an `at` is an index, not epoch ms (about 1970-01-12). */
const EPOCH_FLOOR = 1e9

function sortedUnique(values: number[]): number[] {
  return [...new Set(values)].sort((x, y) => x - y)
}

/**
 * The union axis of the axes given, visible layers only.
 * A datetime axis wins: when any axis is datetime, non-datetime axes
 * cannot align by timestamp and stay out.
 */
export function mergeAxes(axes: Axis[]): Axis | null {
  if (axes.length === 0) return null
  const datetime = axes.some((a) => a.datetime)
  const used = axes.filter((a) => a.datetime === datetime)
  return {
    datetime,
    snapshots: sortedUnique(used.flatMap((a) => a.snapshots)),
    start: Math.min(...used.map((a) => a.start)),
    end: Math.max(...used.map((a) => a.end)),
    buckets: {
      M: sortedUnique(used.flatMap((a) => a.buckets.M)),
      W: sortedUnique(used.flatMap((a) => a.buckets.W)),
      D: sortedUnique(used.flatMap((a) => a.buckets.D)),
    },
    offered: STEPS.filter((s) => used.some((a) => a.offered.includes(s))),
  }
}

/** The index in ascending `starts` of the bucket containing `at`, and whether `at` lies inside the layer's span. */
function pick(
  starts: number[],
  at: number,
  axis: Axis,
  step: Step,
): { index: number; exact: boolean } {
  if (step === "snapshot") {
    let best = 0
    for (let i = 1; i < starts.length; i++) {
      if (Math.abs(starts[i]! - at) < Math.abs(starts[best]! - at)) best = i
    }
    return { index: best, exact: starts[best] === at }
  }
  if (at < starts[0]!) return { index: 0, exact: false }
  if (at >= axis.end) return { index: starts.length - 1, exact: false }
  let index = 0
  for (let i = 0; i < starts.length; i++) if (starts[i]! <= at) index = i
  return { index, exact: true }
}

/** What one layer draws at the clock value, its own whole window, its containing bucket or snapshot, or the nearest one. */
export function layerTime(axis: Axis, clock: ClockValue, merged: Axis): LayerTime {
  const whole = (label: string): LayerTime => ({
    request: { step: "all", window: null },
    shown: axis.start,
    exact: true,
    label,
  })
  if (clock.step === "all" || clock.at === null)
    return whole(bucketLabel("all", axis.start, axis.datetime))
  if (axis.datetime !== merged.datetime) return whole("showing all snapshots")
  const starts = bucketStarts(axis, clock.step)
  if (starts.length === 0) return whole(bucketLabel("all", axis.start, axis.datetime))
  const { index, exact } = pick(starts, clock.at, axis, clock.step)
  const sel: TimeSelection = { step: clock.step, index }
  const shown = starts[index]!
  return {
    request: requestFor(sel, axis),
    shown,
    exact,
    label: bucketLabel(clock.step, shown, axis.datetime),
  }
}

/** The strip's selection for a clock value, the merged bucket containing `at`, the first for `all`. */
export function selectionOf(clock: ClockValue, merged: Axis): TimeSelection {
  if (clock.step === "all" || clock.at === null) return { step: "all", index: 0 }
  const starts = bucketStarts(merged, clock.step)
  if (starts.length === 0) return { step: "all", index: 0 }
  const { index } = pick(starts, clock.at, merged, clock.step)
  return { step: clock.step, index }
}

/** The clock value for a strip selection on the merged axis. */
export function clockOf(sel: TimeSelection, merged: Axis): ClockValue {
  if (sel.step === "all") return { ...ALL_CLOCK }
  const at = bucketStarts(merged, sel.step)[sel.index]
  return at === undefined ? { ...ALL_CLOCK } : { step: sel.step, at }
}
