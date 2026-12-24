import { useEffect, useState } from "react"

// One interval for every caller, so clocks on screen turn over together.
const ticks = new Set<() => void>()
let timer: ReturnType<typeof setInterval> | undefined

function subscribe(tick: () => void): () => void {
  ticks.add(tick)
  timer ??= setInterval(() => ticks.forEach((each) => each()), 1000)
  return () => {
    ticks.delete(tick)
    if (ticks.size > 0) return
    clearInterval(timer)
    timer = undefined
  }
}

/**
 * Forces a re-render every second while `active`, so a duration display
 * reading the wall clock (rather than a value the query returns) counts up
 * live instead of only moving when its data happens to change.
 */
export function useTick(active: boolean): void {
  const [, tick] = useState(0)
  useEffect(() => {
    if (!active) return
    return subscribe(() => tick((n) => n + 1))
  }, [active])
}
