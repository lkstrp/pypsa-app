import type { MessageContext } from "@/lib/api/types"
import { toWireStage } from "./assistant-layout/wire"
import { listPanes } from "./layout/model"
import { descOf, focusedPane, useLayoutStore } from "./layout/store"

/**
 * What the project's workspace shows right now: the whole layout tree and the
 * focused pane's 1-based position. Surfaces that do not resolve are left out.
 * An empty stage when the project has no layout slice yet, so the assistant can
 * still arrange it. Read at send time, so it is not a hook.
 */
export function viewContext(projectId: string): MessageContext {
  const state = useLayoutStore.getState()
  const slice = state.projects[projectId]
  if (!slice) return { stage: null, focused: null }
  const focus = focusedPane({ projects: state.projects, activeProjectId: projectId })
  const { stage, focused } = toWireStage(slice.history.present, projectId, focus?.id)
  return { stage, focused }
}

/** Ids of the project's report tabs in layout order (panes, then tabs). */
export function openReportIds(projectId: string): string[] {
  const slice = useLayoutStore.getState().projects[projectId]
  if (!slice) return []
  return listPanes(slice.history.present).flatMap((pane) =>
    pane.tabs.flatMap((tab) => {
      const desc = descOf(tab.ref, projectId)
      return desc?.kind === "report" ? [desc.reportId] : []
    }),
  )
}
