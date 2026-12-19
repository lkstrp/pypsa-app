import type { Edge } from "../layout/model"

/**
 * How many leading pills fit in a strip. When all fit, all show; otherwise the
 * "N more" chip takes its width first. `gap` is the strip's flex gap, one between
 * every two visible items. At least one pill always shows.
 */
export function fitCount(
  containerWidth: number,
  pillWidths: readonly number[],
  chipWidth: number,
  gap = 0,
) {
  if (pillWidths.length === 0) return 0
  const total = pillWidths.reduce((a, b) => a + b, 0) + gap * (pillWidths.length - 1)
  if (total <= containerWidth) return pillWidths.length
  let used = chipWidth
  let n = 0
  for (const w of pillWidths) {
    if (used + gap + w > containerWidth) break
    used += gap + w
    n++
  }
  return Math.max(1, n)
}

/** Tab slots a pane header offers, three plus the overflow pill once there are more than four. */
export function slotCount(count: number): number {
  return count <= 4 ? count : 3
}

/**
 * Indexes of the pills that show, the first ones that fit, with an active tab
 * beyond the cut taking the last visible slot.
 */
export function visibleIndexes(count: number, fit: number, active: number): Set<number> {
  const shown = new Set(Array.from({ length: Math.min(fit, count) }, (_, i) => i))
  if (count > 0 && active >= fit && fit > 0) {
    shown.delete(fit - 1)
    shown.add(active)
  }
  return shown
}

/** Share of the body, per side, that counts as that edge. */
const EDGE_BAND = 0.22

export type Region = Edge | "center"

/** Which part of the body the pointer is over: the nearest edge inside the band, else the center. */
export function regionAt(x: number, y: number, rect: DOMRect): Region {
  const fx = (x - rect.left) / rect.width
  const fy = (y - rect.top) / rect.height
  const near: [Region, number][] = [
    ["left", fx],
    ["right", 1 - fx],
    ["top", fy],
    ["bottom", 1 - fy],
  ]
  const [region, distance] = near.reduce((a, b) => (b[1] < a[1] ? b : a))
  return distance < EDGE_BAND ? region : "center"
}

/**
 * Whole-percent sizes from a library layout, in child order, summing to 100.
 * Null while any child is missing from it.
 */
export function roundedSizes(layout: Record<string, number>, ids: string[]): number[] | null {
  const raw = ids.map((id) => layout[id])
  if (raw.some((v) => typeof v !== "number" || !Number.isFinite(v))) return null
  const sizes = raw.map((v) => Math.round(v))
  const drift = 100 - sizes.reduce((a, b) => a + b, 0)
  // Rounding drift goes to the largest child.
  sizes[sizes.indexOf(Math.max(...sizes))] += drift
  return sizes
}
