import type { FieldPatch } from "./codec"
import type { TabDescriptor } from "./kinds"
import { useLayoutStore } from "./layout/store"

/**
 * Open (or activate) a surface on the stage, in the pane last interacted with
 * unless `paneId` says otherwise.
 */
export function openTab(
  desc: TabDescriptor,
  opts?: { paneId?: string; background?: boolean; fields?: FieldPatch },
): void {
  useLayoutStore.getState().open(desc, opts)
}

/** Bring the assistant forward on mobile, for non-hook intents. */
export function showChat(): void {
  useLayoutStore.getState().showChat()
}

/** Collapse or restore the desktop chat column, the non-hook counterpart of the key. */
export function toggleChatHidden(): void {
  useLayoutStore.getState().toggleChatHidden()
}

/** Swap the mobile view, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  useLayoutStore.getState().toggleChat()
}
