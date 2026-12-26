import { useSyncExternalStore } from "react"

function subscribe(onChange: () => void) {
  window.addEventListener("resize", onChange)
  return () => window.removeEventListener("resize", onChange)
}

/** A value derived from the window, re-rendering on resize only when it changes. */
export function useWindowValue<T extends string | number | boolean>(read: () => T): T {
  return useSyncExternalStore(subscribe, read)
}
