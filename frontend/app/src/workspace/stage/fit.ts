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

/** Tab slots a group header offers, three plus the overflow pill once there are more than four. */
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
