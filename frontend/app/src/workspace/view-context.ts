import type { MessageContext, TabRef } from "@/lib/api/types"
import type { TabDescriptor } from "./kinds"
import { listPanes } from "./layout/model"
import { descOf, focusedRef, useLayoutStore } from "./layout/store"

/** The API accepts at most this many open tabs. */
const MAX_OPEN = 50

/** The map, library, activity and home tabs name no artifact, so the assistant is not told about them. */
const refOf = (desc: TabDescriptor): TabRef | null => {
  switch (desc.kind) {
    case "map":
    case "library":
    case "activity":
    case "home":
      return null
    case "report":
      return { kind: "report", id: desc.reportId }
    case "network":
      return { kind: "network", id: desc.path }
    case "run":
      return { kind: "run", id: desc.runId }
    case "inputs":
      return { kind: "inputs", id: desc.run }
  }
}

/**
 * What the project's workspace shows right now: the focused pane's active
 * tab, and every other tab of the project (panes in layout order, then tab
 * order, deduplicated). Surfaces that do not resolve are left out. Read at
 * send time, so it is not a hook.
 */
export function viewContext(projectId: string): MessageContext {
  const state = useLayoutStore.getState()
  const slice = state.projects[projectId]
  if (!slice) return { focused: null, open: [] }
  const focusedDesc = (() => {
    const ref = focusedRef({ projects: state.projects, activeProjectId: projectId })
    return ref ? descOf(ref, projectId) : null
  })()
  const focused = focusedDesc ? refOf(focusedDesc) : null
  const seen = new Set<string>(focused ? [`${focused.kind}:${focused.id}`] : [])
  const open: TabRef[] = []
  for (const pane of listPanes(slice.history.present))
    for (const tab of pane.tabs) {
      if (open.length >= MAX_OPEN) return { focused, open }
      const desc = descOf(tab.ref, projectId)
      const ref = desc && refOf(desc)
      if (!ref) continue
      const key = `${ref.kind}:${ref.id}`
      if (seen.has(key)) continue
      seen.add(key)
      open.push(ref)
    }
  return { focused, open }
}
