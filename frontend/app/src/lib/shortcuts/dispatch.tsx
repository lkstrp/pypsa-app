/** The one keydown dispatcher, where features register handlers with `useShortcut` so their gating stays local. */
import { useEffect, useRef } from "react"
import {
  contextOf,
  DEFS,
  matches,
  SHORTCUT_IDS,
  type FocusContext,
  type ShortcutId,
} from "./registry"
import { useBindings, useShortcutStore } from "./store"

interface Registration {
  handler: () => void
  contexts?: readonly FocusContext[]
}

const registrations = new Map<ShortcutId, Registration[]>()

/**
 * Runs `handler` on the shortcut's binding while mounted and `enabled`. The
 * latest registration of an id wins. `contexts` overrides where it applies.
 */
export function useShortcut(
  id: ShortcutId,
  handler: () => void,
  enabled = true,
  contexts?: readonly FocusContext[],
): void {
  const latest = useRef(handler)
  latest.current = handler
  const contextKey = contexts?.join(",")
  useEffect(() => {
    if (!enabled) return
    const entry: Registration = {
      handler: () => latest.current(),
      contexts: contextKey === undefined ? undefined : (contextKey.split(",") as FocusContext[]),
    }
    registrations.set(id, [...(registrations.get(id) ?? []), entry])
    return () => {
      const rest = (registrations.get(id) ?? []).filter((r) => r !== entry)
      if (rest.length) registrations.set(id, rest)
      else registrations.delete(id)
    }
  }, [id, enabled, contextKey])
}

/** Mounted once, the single window keydown listener. */
export function ShortcutHost() {
  const bindings = useBindings()
  const live = useRef(bindings)
  live.current = bindings

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      // A component that consumed the key (an Esc that closed its overlay) claims it with preventDefault.
      if (e.defaultPrevented || e.isComposing || useShortcutStore.getState().recording) return
      const context = contextOf(e.target)
      for (const id of SHORTCUT_IDS) {
        const reg = registrations.get(id)?.at(-1)
        if (!reg || !matches(live.current[id], e)) continue
        if (!(reg.contexts ?? DEFS[id].contexts).includes(context)) continue
        e.preventDefault()
        if (e.repeat && !DEFS[id].repeatable) return
        reg.handler()
        return
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  return null
}
