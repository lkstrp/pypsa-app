/**
 * Dirty marks, and forgetting a gone project's workspace. Closing a tab with a
 * stop for unsaved work lives with the stage (`stage/close.ts`). Three closes
 * never ask: `removeProject`, whose project is already gone, and the map delete
 * confirm, whose map is gone. None has anything left to save the edits to.
 */
import type { TabDescriptor } from "./kinds"
import { activeSlice, refOf, useLayoutStore } from "./layout/store"

export const markDirty = (desc: TabDescriptor) =>
  useLayoutStore.getState().markDirty(desc.projectId, refOf(desc))
export const clearDirty = (desc: TabDescriptor) =>
  useLayoutStore.getState().clearDirty(desc.projectId, refOf(desc))
/** `key` is a surface key (`refKey`). */
export const isDirtyKey = (key: string) => !!activeSlice(useLayoutStore.getState())?.dirty[key]

/** Forget a gone project's workspace. Never asks. */
export const removeProject = (projectId: string) =>
  useLayoutStore.getState().removeProject(projectId)
