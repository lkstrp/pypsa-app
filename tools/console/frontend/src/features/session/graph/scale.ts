/** The lanes' time axis, log-compressed between open and close times since a watch can stay open for hours. */
import type { WalkStep } from "@/lib/api/queries"

const MIN_GAP = 56
const MAX_GAP = 200

export interface Scale {
  /** Where an `opened_at` or `closed_at` of the steps sits, in px. */
  x(time: string): number
  /** The axis end, where an unclosed step runs to. */
  end: number
}

export function buildScale(steps: WalkStep[]): Scale {
  const times = steps
    .flatMap((s) => (s.closed_at === null ? [s.opened_at] : [s.opened_at, s.closed_at]))
    .map((t) => Date.parse(t))
    .sort((a, b) => a - b)
  const positions = new Map<number, number>()
  let last = 0
  times.forEach((time, i) => {
    if (positions.has(time)) return
    if (i > 0) last += Math.min(MAX_GAP, MIN_GAP + 40 * Math.log2(1 + (time - times[i - 1]) / 60_000))
    positions.set(time, last)
  })
  return { x: (time) => positions.get(Date.parse(time))!, end: last + MIN_GAP }
}
