import type { TabKindId } from "@/workspace"
import { LIBRARY_KINDS, type KindList } from "./model"

/** Every library kind's list for a project, in `LIBRARY_KINDS` order. */
export function useProjectListing(projectId: string | undefined): KindList[] {
  // A fixed loop over a static table, so the hooks run in the same order every render.
  return LIBRARY_KINDS.map((kind) => ({
    kind: kind.id as TabKindId,
    ...kind.explorer!.useList(projectId),
  }))
}
