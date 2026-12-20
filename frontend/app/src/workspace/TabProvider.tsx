import { useCallback, useMemo, type ReactNode } from "react"
import { tabKey, type FieldPatch } from "./codec"
import { TabContext, type TabContextValue } from "./hooks"
import type { ScratchSection, TabDescriptor } from "./kinds"
import { refKey } from "./layout/model"
import { refOf, useLayoutStore } from "./layout/store"
import type { ScratchPatch, TabState } from "./types"

const NO_STATE: TabState = { fields: {}, scratch: {} }

/**
 * Provides a surface's view state (fields and scratch) to its content. The
 * state lives in the layout store, keyed by surface, so it survives a move.
 */
export function TabProvider({
  groupId,
  desc,
  children,
}: {
  groupId: string
  desc: TabDescriptor
  children: ReactNode
}) {
  const ref = useMemo(() => refOf(desc), [desc])
  const key = refKey(ref)
  const state = useLayoutStore((s) => s.projects[desc.projectId]?.viewState[key])
  const setFields = useCallback(
    (patch: FieldPatch) => useLayoutStore.getState().setFields(ref, patch),
    [ref],
  )
  const setScratch = useCallback(
    (section: ScratchSection, patch: ScratchPatch) =>
      useLayoutStore.getState().setScratch(ref, section, patch),
    [ref],
  )
  const value = useMemo<TabContextValue>(
    () => ({
      groupId,
      // The entry key stays the attention key (`tabKey`), not the layout's surface key.
      entry: { key: tabKey(desc), desc, state: state ?? NO_STATE },
      setFields,
      setScratch,
    }),
    [groupId, desc, state, setFields, setScratch],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}
