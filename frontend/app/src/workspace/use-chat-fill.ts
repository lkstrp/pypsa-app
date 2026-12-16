/** Whether the chat fills the whole frame: the stage has no open tabs and no `empty` renderer. */
import { useEffect, useSyncExternalStore } from "react"
import { isStageEmpty, useLayoutStore } from "./layout/store"

// Set by the mounted WorkspaceFrame.
let hasEmptyContent = false
const listeners = new Set<() => void>()

const subscribe = (l: () => void) => {
  listeners.add(l)
  return () => listeners.delete(l)
}

const setHasEmptyContent = (v: boolean) => {
  if (hasEmptyContent === v) return
  hasEmptyContent = v
  listeners.forEach((l) => l())
}

/** Declares, while mounted, that an empty stage has content of its own. */
export function useDeclareEmptyContent(has: boolean): void {
  useEffect(() => {
    setHasEmptyContent(has)
    return () => setHasEmptyContent(false)
  }, [has])
}

export const useChatFill = (): boolean => {
  const empty = useLayoutStore(isStageEmpty)
  const hasContent = useSyncExternalStore(subscribe, () => hasEmptyContent)
  return empty && !hasContent
}
