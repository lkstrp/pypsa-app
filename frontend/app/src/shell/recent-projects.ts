/**
 * A user's recently opened projects. The active project goes first if missing
 * from the store's own recents, ids the project list no longer returns are
 * dropped (a deleted project), and the result is capped at five.
 */
import { PROJECT_NAME_LOOKUP, useProjects } from "@/lib/api/queries"
import type { ProjectResponse } from "@/lib/api/types"
import { useProjectId } from "@/workspace"
import { RECENTS_CAP, useShellStore } from "./store"

/** The fields a recent row shows, under the API's names, so it reads like a project list row. */
export type RecentProject = Pick<ProjectResponse, "id" | "name" | "effective_role" | "updated_at">

export function useRecentProjects(): {
  projects: RecentProject[]
  isPending: boolean
} {
  const activeProjectId = useProjectId()
  const recentProjects = useShellStore((s) => s.recentProjects)
  const { data, isPending } = useProjects(PROJECT_NAME_LOOKUP)

  const rows = new Map(
    (data?.data ?? []).map(({ id, name, effective_role, updated_at }) => [
      id,
      { id, name, effective_role, updated_at },
    ]),
  )
  // Ids the query no longer returns are deleted projects, so they are dropped.
  const resolve = (ids: string[]): RecentProject[] =>
    ids.flatMap((id) => {
      const row = rows.get(id)
      return row ? [row] : []
    })

  const resolvedRecents = resolve(recentProjects)
  // The active project must show, marked, even if it hasn't made it into recents yet.
  const projects = (
    activeProjectId && !resolvedRecents.some((p) => p.id === activeProjectId)
      ? [...resolve([activeProjectId]), ...resolvedRecents]
      : resolvedRecents
  ).slice(0, RECENTS_CAP)

  return { projects, isPending }
}
