import type { MessageContext } from "@/lib/api/types"
import { toWireStage } from "./assistant-layout/wire"
import { shownSection } from "./attention"
import { tabKey } from "./codec"
import { fieldOf, kindOf } from "./kinds"
import { listTabs, refKey, type SurfaceRef } from "./layout/model"
import type { TabState } from "./types"
import { descOf, focusedGroup, useLayoutStore } from "./layout/store"

/**
 * The section and item a tab reports, the stored section else the one on screen else the
 * kind's default, for kinds with an item field only.
 */
function viewOf(ref: SurfaceRef, projectId: string, viewState: Record<string, TabState>) {
  const desc = descOf(ref, projectId)
  if (!desc) return {}
  const kind = kindOf(desc)
  if (!fieldOf(kind, "item")) return {}
  const fields = viewState[refKey(ref)]?.fields ?? {}
  const section = fields.section || shownSection(tabKey(desc)) || kind.defaultSection(undefined)
  if (!section) return {}
  return { section, ...(fields.item ? { item: fields.item } : {}) }
}

/**
 * What the project's workspace shows right now: the groups as a stage tree and the
 * focused group's 1-based position. Surfaces that do not resolve are left out.
 * An empty stage when the project has no layout slice yet, so the assistant can
 * still arrange it. Read at send time, so it is not a hook.
 */
export function viewContext(projectId: string): MessageContext {
  const state = useLayoutStore.getState()
  const slice = state.projects[projectId]
  if (!slice) return { stage: null, focused: null }
  const focus = focusedGroup({ projects: state.projects, activeProjectId: projectId })
  const { stage, focused } = toWireStage(slice.history.present, projectId, focus?.id, (ref) =>
    viewOf(ref, projectId, slice.viewState),
  )
  return { stage, focused }
}

/** Ids of the project's report tabs in layout order (groups, then tabs). */
export function openReportIds(projectId: string): string[] {
  const slice = useLayoutStore.getState().projects[projectId]
  if (!slice) return []
  return listTabs(slice.history.present).flatMap((tab) => {
    const desc = descOf(tab.ref, projectId)
    return desc?.kind === "report" ? [desc.reportId] : []
  })
}
