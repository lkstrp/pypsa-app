/** Cubic ease-out for `t` from 0 to 1. */
export function easeOut(t: number): number {
  return 1 - (1 - t) ** 3
}

/** Every duration and easing the charts, the map and the report caret use. */
export const MOTION = Object.freeze({
  update: Object.freeze({ durationMs: 700, easing: easeOut }),
  settleMs: 1,
  snapMs: 0,
  /** The longest line that tweens, room for a year of hours. */
  maxLinePoints: 10_000,
  caret: Object.freeze({ budgetMs: 2000, selectMs: 650, charMs: 13, frameMs: 17 }),
})
