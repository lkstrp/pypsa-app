import { isStageEmpty, openTab, useLayoutStore } from "@/workspace"

/** Open Home as a tab, or only close the chat where an empty stage below md already shows Home. */
export function openHome(projectId: string): void {
  const store = useLayoutStore.getState()
  if (isStageEmpty(store) && !store.chatOnly) return store.showEditor()
  openTab({ kind: "home", projectId })
}
