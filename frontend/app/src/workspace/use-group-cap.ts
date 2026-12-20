import { useEffect } from "react"
import { useLayoutStore } from "./layout/store"
import { MAX_GROUPS, NARROW_MAX_GROUPS, WIDE_MIN_PX } from "./layout/model"

/** Keeps the store's group cap at 3 from 1440 px up and at 2 below, folding when it drops. */
export function useGroupCap(): void {
  useEffect(() => {
    const mql = window.matchMedia(`(min-width: ${WIDE_MIN_PX}px)`)
    const apply = () =>
      useLayoutStore.getState().setMaxGroups(mql.matches ? MAX_GROUPS : NARROW_MAX_GROUPS)
    apply()
    mql.addEventListener("change", apply)
    return () => mql.removeEventListener("change", apply)
  }, [])
}
