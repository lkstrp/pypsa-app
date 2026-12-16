import type { FieldPatch } from "./codec"
import type { TabDescriptor } from "./kinds"
import { useLayoutStore } from "./layout/store"

/**
 * Open (or activate) a surface on the stage, in the pane last interacted with
 * unless `paneId` says otherwise. The URL follows via UrlSync. The store brings
 * the editor forward, so a tab is never left hidden behind the mobile
 * full-frame chat.
 */
export function openTab(
  desc: TabDescriptor,
  opts?: { paneId?: string; background?: boolean; fields?: FieldPatch },
): void {
  useLayoutStore.getState().open(desc, opts)
}

/** Show the chat on whichever surface the viewport uses. For non-hook intents (palette, new-chat, run links). */
export function showChat(): void {
  useLayoutStore.getState().showChat()
}

/** Toggle likewise, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  useLayoutStore.getState().toggleChat()
}
