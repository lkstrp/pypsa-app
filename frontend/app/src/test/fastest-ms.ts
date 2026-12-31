import { expect } from "vitest"

/** The fastest of three runs, so a busy machine does not fail a time bound. */
export function fastestMs(run: () => void): number {
  return Math.min(
    ...Array.from({ length: 3 }, () => {
      const start = performance.now()
      run()
      return performance.now() - start
    }),
  )
}

/**
 * Expects `run` on an input of `size` to stay under `boundMs`. A slow machine may take longer, but
 * then no more than 8 times what a quarter of the input takes: linear work takes 4 times that,
 * quadratic work 16 times.
 */
export function expectLinearCost(run: (size: number) => () => void, size: number, boundMs: number) {
  let ms = fastestMs(run(size))
  if (ms < boundMs) return
  let quarterMs = fastestMs(run(size / 4))
  // The machine may have been busy during only one of the two measurements, so time both again.
  for (let retry = 0; retry < 2 && (quarterMs >= boundMs || ms >= 8 * quarterMs); retry++) {
    ms = Math.min(ms, fastestMs(run(size)))
    if (ms < boundMs) return
    quarterMs = Math.min(quarterMs, fastestMs(run(size / 4)))
  }
  expect(quarterMs, `a quarter of the input, the whole took ${ms} ms`).toBeLessThan(boundMs)
  expect(ms, `the whole input, a quarter took ${quarterMs} ms`).toBeLessThan(8 * quarterMs)
}
