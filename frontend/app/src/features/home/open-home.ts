import { isStageEmpty, openTab, useLayoutStore } from "@/workspace"

/**
 * Open Home as a tab. An empty stage already shows Home, so only the mobile chat in front of it goes,
 * except while chat-only, when no stage shows and the tab brings it in.
 */
export function openHome(projectId: string): void {
  const store = useLayoutStore.getState()
  if (isStageEmpty(store) && !store.chatOnly) return store.showEditor()
  openTab({ kind: "home", projectId })
}
