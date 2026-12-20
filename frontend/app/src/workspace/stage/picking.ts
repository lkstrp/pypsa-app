import { useSyncExternalStore } from "react"
import { focusedGroup, useLayoutStore } from "../layout/store"

let count = 0
const listeners = new Set<() => void>()
const emit = () => listeners.forEach((l) => l())
const subscribe = (l: () => void) => {
  listeners.add(l)
  return () => void listeners.delete(l)
}

/** Start picking a surface, lighting the default target group until the returned idempotent release runs. */
export function beginPicking(): () => void {
  let released = false
  count += 1
  emit()
  return () => {
    if (released) return
    released = true
    count -= 1
    emit()
  }
}

/** Whether any picker is active, for the empty stage that has no group to target. */
export function usePicking(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => count > 0,
    () => false,
  )
}

/** Whether a picker is active and this group is the default target. */
export function usePickingLit(groupId: string): boolean {
  const picking = usePicking()
  const isTarget = useLayoutStore((s) => focusedGroup(s)?.id === groupId)
  return picking && isTarget
}
