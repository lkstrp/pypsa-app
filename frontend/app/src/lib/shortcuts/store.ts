/** Per-user shortcut bindings in localStorage, keyed by the signed-in user's id. */
import { useMemo } from "react"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"
import { useAuth } from "@/lib/stores/auth"
import {
  conflictFor,
  formatBinding,
  DEFS,
  isValidBinding,
  SHORTCUT_IDS,
  UNBOUND,
  type ShortcutId,
} from "./registry"

/** An id mapped to `UNBOUND` is deliberately without a key. */
type Overrides = Partial<Record<ShortcutId, string>>

interface ShortcutState {
  overrides: Record<string, Overrides>
  /** A settings row is capturing a key, so the dispatcher stays inert. Never persisted. */
  recording: boolean
  setBinding: (user: string, id: ShortcutId, binding: string) => void
  reset: (user: string, id: ShortcutId) => void
  resetAll: (user: string) => void
  setRecording: (on: boolean) => void
}

const IDS: ReadonlySet<string> = new Set(SHORTCUT_IDS)

/** The user key when auth is off. */
const LOCAL_USER = "local"

function parseOverrides(raw: unknown): Partial<ShortcutState> {
  if (!isRecord(raw) || !isRecord(raw.overrides)) return {}
  const overrides: Record<string, Overrides> = {}
  for (const [user, mine] of Object.entries(raw.overrides)) {
    if (!isRecord(mine)) continue
    const kept: Overrides = {}
    for (const [id, binding] of Object.entries(mine)) {
      if (
        IDS.has(id) &&
        typeof binding === "string" &&
        (binding === UNBOUND || isValidBinding(binding))
      ) {
        kept[id as ShortcutId] = binding
      }
    }
    if (Object.keys(kept).length) overrides[user] = kept
  }
  return { overrides }
}

export const useShortcutStore = create<ShortcutState>()(
  persist(
    (set) => ({
      overrides: {},
      recording: false,
      setBinding: (user, id, binding) =>
        set((s) => ({
          overrides: { ...s.overrides, [user]: { ...s.overrides[user], [id]: binding } },
        })),
      reset: (user, id) =>
        set((s) => {
          const { [id]: _dropped, ...rest } = s.overrides[user] ?? {}
          const { [user]: _old, ...others } = s.overrides
          return { overrides: Object.keys(rest).length ? { ...others, [user]: rest } : others }
        }),
      resetAll: (user) =>
        set((s) => {
          const { [user]: _old, ...others } = s.overrides
          return { overrides: others }
        }),
      setRecording: (recording) => set({ recording }),
    }),
    persisted<ShortcutState, { overrides: Record<string, Overrides> }>(
      "pypsa-shortcuts",
      parseOverrides,
      (s) => ({ overrides: s.overrides }),
    ),
  ),
)

/** A user's own key wins over another shortcut's default, which then has no key. */
function merge(overrides: Overrides | undefined): Record<ShortcutId, string> {
  const own = {} as Record<ShortcutId, string>
  for (const id of SHORTCUT_IDS) own[id] = overrides?.[id] ?? UNBOUND
  const out = { ...own }
  for (const id of SHORTCUT_IDS) {
    if (overrides?.[id] !== undefined) continue
    const { binding } = DEFS[id]
    out[id] = conflictFor(own, id, binding) ? UNBOUND : binding
  }
  return out
}

/** This user's own bindings, and the defaults that none of them takes. */
export function effectiveBindings(user: string): Record<ShortcutId, string> {
  return merge(useShortcutStore.getState().overrides[user])
}

/** The signed-in user's id, or "local" when auth is off. */
export function useUserKey(): string {
  return useAuth().user?.id ?? LOCAL_USER
}

/** The current user's effective bindings, live. */
export function useBindings(): Record<ShortcutId, string> {
  const user = useUserKey()
  const mine = useShortcutStore((s) => s.overrides[user])
  return useMemo(() => merge(mine), [mine])
}

/** The current user's binding for one shortcut as it reads on screen. */
export function useShortcutLabel(id: ShortcutId): string {
  return formatBinding(useBindings()[id])
}
