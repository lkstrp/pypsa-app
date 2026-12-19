import { useLayoutEffect, useState, type RefObject } from "react"

export interface StripMetrics {
  /** Width of the area the pills and chip share. */
  width: number
  /** Natural width of every pill, visible or not, in tab order. */
  pillWidths: number[]
  /** Width of the "N more" chip; an estimate while it is not shown. */
  chipWidth: number
  /** The strip's flex gap between two visible items. */
  gap: number
}

/** Used until the chip has been rendered once and can be measured. */
export const CHIP_FALLBACK_WIDTH = 72

/**
 * A pill's width before the strip shrinks it, capped at its own max-width. Visible
 * pills may shrink so a single forced pill leaves room for the chip.
 */
export function naturalWidth(pill: HTMLElement): number {
  let width = pill.offsetWidth
  pill.querySelectorAll<HTMLElement>(".truncate").forEach((label) => {
    width += Math.max(0, label.scrollWidth - label.clientWidth)
  })
  const max = parseFloat(getComputedStyle(pill).maxWidth)
  return Number.isFinite(max) ? Math.min(width, max) : width
}

const same = (a: StripMetrics | null, b: StripMetrics) =>
  !!a &&
  a.width === b.width &&
  a.chipWidth === b.chipWidth &&
  a.gap === b.gap &&
  a.pillWidths.length === b.pillWidths.length &&
  a.pillWidths.every((w, i) => w === b.pillWidths[i])

/**
 * Observes a pill strip's width, its `[data-pill]` and `[data-chip]` children. Null until measured.
 * With `area`, the width is the area's less its `[data-strip-aside]` child.
 */
export function useStripMetrics(
  ref: RefObject<HTMLElement | null>,
  signature: string,
  area?: RefObject<HTMLElement | null>,
): StripMetrics | null {
  const [metrics, setMetrics] = useState<StripMetrics | null>(null)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    let chipWidth = CHIP_FALLBACK_WIDTH
    const measure = () => {
      const chip = el.querySelector<HTMLElement>("[data-chip]")
      if (chip) chipWidth = chip.offsetWidth
      const box = area?.current
      const aside = box?.querySelector<HTMLElement>("[data-strip-aside]")
      const areaGap = box ? parseFloat(getComputedStyle(box).columnGap) || 0 : 0
      const next: StripMetrics = {
        width: box ? box.clientWidth - (aside ? aside.offsetWidth + areaGap : 0) : el.clientWidth,
        pillWidths: [...el.querySelectorAll<HTMLElement>("[data-pill]")].map(naturalWidth),
        chipWidth,
        gap: parseFloat(getComputedStyle(el).columnGap) || 0,
      }
      setMetrics((prev) => (same(prev, next) ? prev : next))
    }
    measure()
    const observer = new ResizeObserver(measure)
    const observeChildren = () =>
      el.querySelectorAll("[data-pill], [data-chip]").forEach((child) => observer.observe(child))
    observer.observe(el)
    if (area?.current) observer.observe(area.current)
    observeChildren()
    // The chip mounts in the render the first measurement causes, after this effect ran.
    const mutations = new MutationObserver(() => {
      observeChildren()
      measure()
    })
    mutations.observe(el, { childList: true })
    return () => {
      observer.disconnect()
      mutations.disconnect()
    }
  }, [ref, area, signature])

  return metrics
}
