/** The drawn height of each gated chart, which holds its place when its page comes back. */
import { createContext, useContext, useEffect, type RefObject } from "react"

/** The last drawn height of each chart by its `keep`, in memory only. */
const heights = new Map<string, number>()

export const keptHeight = (keep: string | undefined) =>
  keep === undefined ? undefined : heights.get(keep)

/** The `keep` of the gate around a chart. */
export const KeepContext = createContext<string | undefined>(undefined)

/** Records the height of `ref` for its gate while `settled`, so a loading box never counts as drawn. */
export function useKeptHeight(ref: RefObject<HTMLElement | null>, settled: boolean) {
  const keep = useContext(KeepContext)
  useEffect(() => {
    if (keep === undefined || !settled || !ref.current) return
    const observer = new ResizeObserver(([entry]) => {
      const height = entry?.contentRect.height
      // Zero when a hidden pane collapses it.
      if (height) heights.set(keep, height)
    })
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [keep, settled, ref])
}
