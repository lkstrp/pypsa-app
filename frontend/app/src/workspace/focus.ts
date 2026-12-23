import { useCallback, useContext } from "react"
import { create } from "zustand"
import { TabContext } from "./hooks"

/** A section and the item to scroll to in it. */
interface Wanted {
  section: string
  item: string
}

interface FocusState {
  /** One pending request per tab key. */
  pending: Record<string, Wanted>
  request: (tabKey: string, wanted: Wanted) => void
  consume: (tabKey: string, wanted: Wanted) => void
}

const useFocusStore = create<FocusState>((set) => ({
  pending: {},
  request: (tabKey, wanted) => set((s) => ({ pending: { ...s.pending, [tabKey]: wanted } })),
  consume: (tabKey, wanted) =>
    set((s) => {
      const held = s.pending[tabKey]
      if (!held || held.section !== wanted.section || held.item !== wanted.item) return s
      const { [tabKey]: _taken, ...rest } = s.pending
      return { pending: rest }
    }),
}))

/** Ask a tab's section to scroll to an item and ring it. */
export function requestFocus(tabKey: string, section: string, item: string): void {
  useFocusStore.getState().request(tabKey, { section, item })
}

/**
 * The item a section of the surrounding tab is asked to focus, the tab's stored item, the call
 * that marks the request handled, and the call that sets the stored item (null clears it).
 * Outside a tab it does nothing.
 */
export function useItemFocus(section: string): {
  wanted: string | undefined
  item: string | undefined
  consume: () => void
  setItem: (id: string | null) => void
} {
  const ctx = useContext(TabContext)
  const key = ctx?.entry.key
  const setFields = ctx?.setFields
  const pending = useFocusStore((s) => (key ? s.pending[key] : undefined))
  const wanted = pending?.section === section ? pending.item : undefined
  const take = useFocusStore((s) => s.consume)
  const consume = useCallback(() => {
    if (key && wanted !== undefined) take(key, { section, item: wanted })
  }, [take, key, section, wanted])
  const setItem = useCallback((id: string | null) => setFields?.({ item: id }), [setFields])
  return { wanted, item: ctx?.entry.state.fields.item, consume, setItem }
}

/** Drop every pending request, for tests. */
export function resetFocus(): void {
  useFocusStore.setState({ pending: {} })
}
