import { useCallback, useMemo, type ReactNode } from "react"
import { tabKey, type FieldPatch } from "./codec"
import { TabContext, useFocusedDescriptor, type TabContextValue } from "./hooks"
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
  paneId,
  desc,
  children,
}: {
  paneId: string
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
      paneId,
      // The entry key stays the attention key (`tabKey`), not the layout's surface key.
      entry: { key: tabKey(desc), desc, state: state ?? NO_STATE },
      setFields,
      setScratch,
    }),
    [paneId, desc, state, setFields, setScratch],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

/**
 * The focused tab (active tab of the default target pane) as the tab context,
 * for a panel outside the stage that acts on that tab (a kind's sidebar `View`).
 * Renders nothing while no tab is open.
 */
export function FocusedTabProvider({ children }: { children: ReactNode }) {
  const paneId = useLayoutStore((s) => {
    const slice = s.activeProjectId ? s.projects[s.activeProjectId] : undefined
    return slice?.lastPaneId ?? ""
  })
  const desc = useFocusedDescriptor()
  if (!desc) return null
  return (
    <TabProvider paneId={paneId} desc={desc}>
      {children}
    </TabProvider>
  )
}
