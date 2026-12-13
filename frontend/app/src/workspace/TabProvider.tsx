import { useCallback, useMemo, type ReactNode } from "react"
import type { FieldPatch } from "./codec"
import { TabContext, type TabContextValue } from "./hooks"
import type { ScratchSection } from "./kinds"
import type { ScratchPatch } from "./types"
import { activeEntry, focusedGroup, useTabStore } from "./store"

export function TabProvider({
  groupId,
  entry,
  isFocused,
  children,
}: Pick<TabContextValue, "groupId" | "entry" | "isFocused"> & { children: ReactNode }) {
  const key = entry.key
  const setFields = useCallback(
    (patch: FieldPatch) => useTabStore.getState().setFields(groupId, key, patch),
    [groupId, key],
  )
  const setScratch = useCallback(
    (section: ScratchSection, patch: ScratchPatch) =>
      useTabStore.getState().setScratch(groupId, key, section, patch),
    [groupId, key],
  )
  const value = useMemo(
    () => ({ groupId, entry, isFocused, setFields, setScratch }),
    [groupId, entry, isFocused, setFields, setScratch],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

/**
 * The focused group's active tab as the tab context, for a panel outside the editor that acts on
 * that tab (a kind's sidebar `View`). Renders nothing while no tab is open.
 */
export function FocusedTabProvider({ children }: { children: ReactNode }) {
  const groupId = useTabStore((s) => focusedGroup(s).id)
  const entry = useTabStore((s) => activeEntry(focusedGroup(s)))
  if (!entry) return null
  return (
    <TabProvider groupId={groupId} entry={entry} isFocused>
      {children}
    </TabProvider>
  )
}
