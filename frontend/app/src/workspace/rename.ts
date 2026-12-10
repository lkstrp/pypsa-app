/** Which artifact is being renamed inline, and on which surface. */
import { create } from "zustand"
import type { TabKindId } from "./kinds"

export interface Renaming {
  kind: TabKindId
  /** The tab key of the artifact. */
  key: string
  where: "tab" | "row"
}

export const useRenameStore = create<{
  renaming: Renaming | null
  startRename: (renaming: Renaming) => void
  stopRename: () => void
}>((set) => ({
  renaming: null,
  startRename: (renaming) => set({ renaming }),
  stopRename: () => set({ renaming: null }),
}))

/** Finish an inline rename: close the input, and apply `value` unless it was cancelled, empty or unchanged. */
export function finishRename(
  value: string | null,
  current: string | undefined,
  apply: (name: string) => void,
) {
  useRenameStore.getState().stopRename()
  const name = value?.trim()
  if (name && name !== current) apply(name)
}
