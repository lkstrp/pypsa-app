import { useEffect } from "react"
import { useWindowValue } from "@/lib/hooks/use-window-value"
import { useLayoutStore } from "./layout/store"
import { groupCap } from "./window-rule"

/** Keeps the store's group cap at what fits the window, folding and restoring as it changes. */
export function useGroupCap(): void {
  const cap = useWindowValue(() => groupCap(window.innerWidth))
  useEffect(() => useLayoutStore.getState().setMaxGroups(cap), [cap])
}
