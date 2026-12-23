import { create } from "zustand"

/** The tab key a chart card under the pointer or focus points at, in memory only. */
export const useHighlight = create<{ key: string | null }>(() => ({ key: null }))

export const highlightTab = (key: string | null): void => useHighlight.setState({ key })

export const useTabHighlighted = (key: string): boolean => useHighlight((s) => s.key === key)
